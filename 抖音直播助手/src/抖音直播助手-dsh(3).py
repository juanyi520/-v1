#!/usr/bin/env python3
"""
抖音直播助手（无 AI 版本）
- 自动进入指定关键词的直播间
- 自动点赞（带抖动）
- 进入直播间满 60 秒后触发全局排程起点
- 全局排程按 schedule 依次发送不重复评论
- 进入直播间后每 60 秒做一次【严格审查】是否仍在【目标】直播间：
    · 一次性界面快照取证（activity / package / 控件 / 全部可见文本），
      硬否决（切出抖音、直播结束、个人主页、推荐页卡片、首页 tab、缺输入框）
      + 多证据打分（输入框、评论框文案、发送、房间独有控件、关键词位置），
      不再凭「一个 EditText + 关键词可见」就判定在房间里
    · 每次审查打印完整证据清单与得分，便于实机核对
    · 连续多次审查异常才确认掉线；点赞批次内还有即时复查，掉线即停点赞
    · 确认离开 → 暂停点赞 → 退出抖音并清理后台 → 重新进入抖音，按原逻辑
      （直播入口 → 滑动寻找目标 → 点击进入）重新进入目标直播间
    · 重新进入后按原方式继续点赞与评论（全局排程不重置、不中断）
- 【防走丢】寻找直播间阶段（直播入口点击 / 上滑找目标）每次操作前先做页面状态
  分类判定：误入别人直播间 → 立即退出；误入首页视频流/个人主页/异常页/切出抖音
  → 按「返回键逐级退出 → 重启抖音重走直播入口」两段式恢复回直播推荐页；
  恢复连续失败则终止寻找，绝不在非推荐页继续盲滑盲点
- 【启动前配置】点赞开关/点赞频率、预设评论、审核时长、运行时长等全部集中配置：
    · 字段定义、默认值、取值范围与校验规则见 runtime_config.py
    · 界面在点击「开始运行」时读取一次 → 校验 → 生成不可变快照并锁定
    · 运行中核心统一通过 cfg(key) 读取该快照；界面控件、预设文件与
      apply_to_core / lock_runtime_config 均拒绝二次写入，只能等本轮结束解锁
    · 未注入快照（例如直接 python 运行本文件）时 cfg() 回落到下方模块常量
"""

import json
import os
import time
import random
import re
import threading
from concurrent.futures import ThreadPoolExecutor

import adbutils
import uiautomator2 as u2

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


# ============================================================
# 一、全局配置
# ============================================================

PACKAGE = "com.ss.android.ugc.aweme"                    # 抖音包名
TARGET_LIVE_KEYWORD = "示例直播间关键词"      # 目标直播间关键词（运行时以界面配置为准）
SEARCH_TEXT = TARGET_LIVE_KEYWORD                        # 兼容字段

# ---------- 点赞参数 ----------
TAP_COUNT_PER_BATCH = 180       # 每批点赞次数
JITTER_PX = 30                  # 坐标抖动像素
BASE_DELAY = 0.12               # 单击基础间隔（秒）
BATCH_SLEEP = 1                 # 批次之间的休息时间

# ---------- 评论参数 ----------
COMMENT_INTERVAL = 241          # 保留常量（未使用）
MAX_COMMENTS = 7                # 保留常量（未使用）
REST_TEXT_KEYWORDS = ["休息一下", "请休息一下"]   # 触发停止的关键词

# ---------- 评论排程（优先级：机型规则 JSON → 旧评论预设.txt → comment_script.json → 内置排程） ----------
# 预设台词校验用：表情符号 / 颜文字常用区间
EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002700-\U000027BF\U0001F600-\U0001F64F"
    "\U00002600-\U000026FF\U0001F900-\U0001F9FF\uFE0F]"
)
# 「评论规则.json」为界面「评论预设」页维护的机型规则文件：
#   {"rules": [{"model": "机型", "minute": 3, "text": "台词"}]}
# 含义：某机型在进入直播间后的第 N 分钟发送某条台词，按机型自动匹配在线设备。
COMMENT_RULE_FILE = os.path.join(BASE_DIR, "评论规则.json")
# 旧版文本预设（已弃用，仅作兼容读取）：每行 时间(分:秒)  @设备号  台词
COMMENT_PRESET_FILE = os.path.join(BASE_DIR, "评论预设.txt")
# 由「剧本引擎.py」生成的 comment_script.json；存在即优先使用，缺席则回落到内置排程
COMMENT_SCRIPT_FILE = os.path.join(BASE_DIR, "comment_script.json")
USE_SCRIPT_SCHEDULE = True      # True = 有剧本文件就用剧本；False = 强制用内置排程
SHUFFLE_PERSONA_BINDING = True  # True = 每次运行打乱「角色↔设备」绑定（同一账号不固定性格）
SCRIPT_TIME_SCALE = 1.0         # 剧本时间轴缩放（1.0 = 原速；0.5 = 整体压缩一半时长）

# ---------- 设备与滑动参数 ----------
MAX_CONCURRENT_DEVICES = 15     # 最大并发设备数
MAX_RUNTIME = None              # 单设备最大运行时长（None = 不限）
FIRST_COMMENT_DELAY = 60        # 进入直播间后多少秒触发全局排程起点
MAX_SWIPE_ATTEMPTS = 40       # 最大滑动次数（找目标直播间）
SWIPE_WAIT = 2.2                # 每次滑动后的等待
SWIPE_DURATION = 0.55           # 滑动动作时长
SWIPE_START_Y_RATIO = 0.72      # 滑动起始 Y 比例
SWIPE_END_Y_RATIO = 0.28        # 滑动结束 Y 比例

# ---------- 掉线监测与重进 ----------
LIVE_ROOM_CHECK_INTERVAL = 60       # 主检测间隔（秒）；掉线后另有「点赞批次内即时复查」兜底
MISS_CONFIRM_DELAY = 3.0            # 疑似掉线后每隔多少秒做一次完整复审
MISS_CONFIRM_COUNT = 3              # 连续多少次完整审查判为「不在直播间」才确认掉线（审查力度）
REQUIRE_TARGET_KEYWORD_IN_MONITOR = True   # 是否要求目标关键词在【房间标题】可见（推荐页卡片标题不算）
MONITOR_EXTRA_KEYWORDS = []         # 房间内可见的备用关键词（如主播简称），留空则只用主关键词

# ---------- 检测审查力度（核心） ----------
# 判定「仍在直播间」改为多证据打分：任一单独证据（尤其是一个 EditText）不再足以判定在房间里。
ROOM_SCORE_MIN = 6                  # 判定在直播间所需的最低证据分，调高 = 审查更严
MONITOR_STRICT_INPUT = True         # 强制要求直播间底部评论输入框（EditText）存在
MONITOR_USE_ACTIVITY = True         # 把当前 activity 含 live 作为强证据
MONITOR_DEBUG_DETAIL = True         # 每次检测打印完整审查报告（activity/特征/关键词/得分）
LIKE_CHECK_EVERY_N_TAPS = 15        # 点赞批次内每多少次点击做一次即时审查（0 = 关闭）
LIKE_MISS_CONFIRM = 2               # 点赞内即时审查连续异常几次才触发重进

ROOM_MARKERS = [                    # 直播间独有特征（推荐页/首页一般没有）
    "说点什么", "说点啥", "发送", "在线观众", "人气榜", "小时榜", "贡献榜",
    "清屏", "公屏", "弹幕", "粉丝团", "福袋", "连麦", "送出", "送礼物",
    "礼物", "购物车", "主播", "点赞", "分享",
]
ROOM_INPUT_MARKERS = ["说点什么", "说点啥", "发条弹幕", "说点什么..."]  # 评论输入框 hint
LEAVE_MARKERS = [                   # 明确「已离开直播间」的页面特征
    "人在看", "直播中", "更多直播", "直播广场", "精选直播", "进入直播间",
    "猜你喜欢", "同城", "搜索", "首页", "推荐", "关注",
]
CARD_MARKERS = ["人在看", "直播中", "更多直播", "直播广场", "精选直播", "进入直播间"]
ROOM_END_MARKERS = [                # 直播结束 / 异常提示，出现即视为掉线
    "直播已结束", "主播暂时离开", "主播已下播", "直播已关闭", "直播间不存在",
    "直播中断", "已退出直播间", "网络异常", "加载失败", "点击重试",
]
PROFILE_MARKERS = ["抖音号", "获赞", "粉丝"]      # 个人主页
SYSTEM_POPUP_PACKAGES = [           # 系统弹窗包名白名单（这些不算「切出抖音」）
    "com.android.permissioncontroller", "com.android.systemui",
    "com.android.packageinstaller", "android",
]
# ---------- 掉线后：退出抖音 + 清理后台 + 重启 ----------
CLEAR_BACKGROUND_ON_REENTER = True   # 重进前是否退出抖音并清理后台最近任务
RECENT_CLEAR_KEYWORDS = ["清除全部", "全部关闭", "一键清理", "清空", "清除", "清理"]  # 最近任务页的清理按钮文案
RECENT_OPEN_WAIT = 1.2              # 打开最近任务后的等待（秒）
CLEANUP_STEP_WAIT = 0.8             # 清理流程各步骤之间的等待（秒）
RECENT_SWIPE_TIMES = 2              # 找不到清理按钮时，上滑关闭卡片的次数
RECOVER_RETRY_WAIT = 30             # 一次重进失败后等待多少秒再重试
RECOVER_VERIFY_ROUNDS = 2           # 执行重启前的完整审查复核轮数（防止误判就清后台）
RECOVER_VERIFY_DELAY = 1.5          # 每轮复核间隔（秒）
MAX_RECOVER_ATTEMPTS = 3            # 最大连续重进失败次数（0 = 不限）
SCHEDULER_WAIT_RECOVER = 45         # 排程发送时，设备正在重进中的最长等待秒数

# ---------- 寻找直播间阶段：防走丢 ----------
# 每次滑动前先做一次页面状态判定，一旦发现走丢（误入别人直播间 / 首页视频流 /
# 个人主页 / 搜索页 / 切出抖音），立即执行「走丢恢复」回到直播推荐页再继续找。
NAV_STATE_CHECK_EVERY_SWIPE = True   # 每次滑动前做页面状态判定
NAV_BACK_MAX = 4                     # 走丢后最多按几次返回键尝试回推荐页
NAV_ENTRANCE_RETRY_MAX = 2           # 返回键无效时，重启抖音重走直播入口的次数
NAV_RECOVER_FAIL_LIMIT = 2           # 连续多少次走丢恢复失败则终止本轮寻找
CLICK_FAIL_BEFORE_SWIPE = 3          # 看到目标但连续点击失败几次后才滑动换卡片
CLICK_FAIL_KILL_RESTART = True       # 看到目标但点击失败 → 直接杀掉抖音后台重启重来
CLICK_FAIL_RESTART_LIMIT = 2         # 连续杀后台重来的次数上限（超过则退回滑动策略）


# ============================================================
# 一·B、运行配置快照（启动时锁定 · 运行中只读）
# ============================================================
# 界面在「开始运行」时把校验后的配置快照写入并锁定。锁定后：
#   · 不允许再次 lock，快照自身也拒绝任何属性/字典写入
#   · 所有行为统一通过 cfg(key) 读取（单一读取入口），不再各自读模块常量
# 单独运行本脚本（python "抖音直播助手-dsh(3).py"）时不注入快照，
# cfg() 自动回落到下面的模块常量，保持原有可直接运行的能力。
RUNTIME_CONFIG = None
_CONFIG_LOCKED = False


def lock_runtime_config(snapshot):
    """一次性注入并锁定配置快照；重复调用直接报错"""
    global RUNTIME_CONFIG, _CONFIG_LOCKED
    if _CONFIG_LOCKED:
        raise RuntimeError("本轮配置已锁定，运行期间不可修改")
    if snapshot is None or not hasattr(snapshot, "get"):
        raise ValueError("配置快照无效")
    RUNTIME_CONFIG = snapshot
    _CONFIG_LOCKED = True
    log_for("config", f"运行配置已锁定：{getattr(snapshot, 'locked_text', lambda: '')()}")
    return snapshot


def config_locked():
    """本轮配置是否已锁定"""
    return _CONFIG_LOCKED


def unlock_runtime_config():
    """
    仅在本轮运行完全结束后由界面调用，用于下一轮重新配置。
    运行期间（config_locked=True 且线程仍在跑）不应调用，界面只在 _on_finished 里调用。
    """
    global RUNTIME_CONFIG, _CONFIG_LOCKED
    RUNTIME_CONFIG = None
    _CONFIG_LOCKED = False
    return True


def runtime_config():
    """读取只读快照（未锁定时为 None）"""
    return RUNTIME_CONFIG


def cfg(key, default=None):
    """统一配置读取入口：已锁定读快照，否则回落到模块常量"""
    snap = RUNTIME_CONFIG
    if snap is not None:
        try:
            value = snap.get(key)
        except Exception:
            value = None
        if value is not None:
            return value
    return default


def target_keyword():
    """目标直播间关键词（配置优先，未锁定时用模块常量）"""
    return str(cfg("target_keyword", None) or TARGET_LIVE_KEYWORD)


# ============================================================
# 二、全局状态
# ============================================================

connected_devices = {}          # {serial: device}
device_controls = {}            # {serial: {"commenting": Event}}
connected_lock = threading.Lock()

DEVICE_MODEL_MAP = {}           # {serial: "品牌 型号"}，用于按机型匹配评论规则
model_lock = threading.Lock()

first_comment_event = threading.Event()   # 全局排程起点事件
first_comment_time = None                 # 全局排程起点时间戳
first_comment_lock = threading.Lock()

STOP_EVENT = threading.Event()            # 全局停止事件（界面版「停止」按钮置位）

# 回合代次：每次开始运行自增。旧回合的线程即使仍在阻塞调用里，
# 返回后也会发现代次已变而立即退出（防止“强制停止后又被上一次运行接管”）
RUN_GENERATION = 0
_GEN_LOCK = threading.Lock()


def current_generation():
    return RUN_GENERATION


def begin_run_generation():
    """开启新一轮运行，返回新的回合号；旧回合线程随后会自动失效"""
    global RUN_GENERATION
    with _GEN_LOCK:
        RUN_GENERATION += 1
    return RUN_GENERATION


def run_cancelled(gen=None):
    """本线程是否应立刻退出：全局停止，或自己已不属于当前回合"""
    if STOP_EVENT.is_set():
        return True
    return gen is not None and gen != RUN_GENERATION


def stop_requested():
    """是否已被请求停止（界面版停止按钮 / 脚本调用）"""
    return STOP_EVENT.is_set()


def sleep_interruptible(seconds):
    """可中断的等待：被请求停止时立即返回 False，避免关程序还要等几十秒"""
    end = time.time() + max(0.0, seconds)
    while time.time() < end:
        if STOP_EVENT.is_set():
            return False
        time.sleep(min(0.2, max(0.0, end - time.time())))
    return not STOP_EVENT.is_set()


# ============================================================
# 三、工具函数
# ============================================================

def log_for(serial, msg):
    """打印带时间戳与设备号的日志"""
    print(f"[{time.strftime('%H:%M:%S')}] [{serial}] {msg}", flush=True)


def get_device_ctrl(serial):
    """安全读取单设备控制对象；设备未注册时返回空字典"""
    try:
        with connected_lock:
            return device_controls.get(serial) or {}
    except Exception:
        return {}


def get_live_device(serial):
    """读取当前设备对象（清理后台后可能已重建连接，需动态获取）"""
    try:
        with connected_lock:
            return connected_devices.get(serial)
    except Exception:
        return None


# ---------- 机型登记与匹配（评论规则按机型下发） ----------

def normalize_model(text):
    """机型名归一化：去空格/连接符/括号并转大写，便于「Xiaomi 13」≈「xiaomi-13」"""
    s = str(text or "").upper()
    for ch in " \t\r\n-_()（）[]【】/\\·.":
        s = s.replace(ch, "")
    return s


def register_device_model(serial, model):
    """登记设备机型（界面检测结果与运行时读取的型号都会写进来）"""
    m = str(model or "").strip()
    if not serial or not m:
        return
    with model_lock:
        DEVICE_MODEL_MAP[str(serial)] = m[:40]


def set_device_models(mapping):
    """界面启动时批量登记 {serial: 机型}，让排程无需再等 adb 读型号"""
    for s, m in dict(mapping or {}).items():
        register_device_model(s, m)


def device_model_of(serial):
    with model_lock:
        return DEVICE_MODEL_MAP.get(str(serial), "")


def model_matches(rule_model, device_model):
    """规则机型与设备机型是否匹配：归一化后相等，或一方包含另一方（如「P30」≈「HUAWEI P30」）"""
    a, b = normalize_model(rule_model), normalize_model(device_model)
    if not a or not b:
        return False
    return a == b or a in b or b in a


def fmt_clock(seconds):
    """统一时间格式：90 → 01:30（分:秒，秒级精度）"""
    try:
        s = int(round(float(seconds)))
    except Exception:
        s = 0
    s = max(0, s)
    return f"{s // 60:02d}:{s % 60:02d}"


def read_device_model(d, serial=None):
    """读取设备机型：优先 u2 的 device_info，其次 adbutils 属性，失败返回空串"""
    serial = serial or getattr(d, "serial", None)
    try:
        info = getattr(d, "device_info", None) or {}
        model = str(info.get("model") or "").strip()
        brand = str(info.get("brand") or "").strip()
        label = (f"{brand} {model}".strip() if brand else model).strip()
        if label:
            return label[:40]
    except Exception:
        pass
    try:
        dev = adbutils.AdbClient().device(serial)
        try:
            model = str(dev.prop.model or "").strip()
        except Exception:
            model = ""
        try:
            brand = str(dev.prop.get("ro.product.brand") or "").strip()
        except Exception:
            brand = ""
        label = (f"{brand} {model}".strip() if brand else model).strip()
        return label[:40]
    except Exception:
        return ""


# ============================================================
# 四、点赞与休息检测
# ============================================================

def tap_center_with_jitter_for_device(d, serial=None, count=None,
                                      jitter=None, base_delay=None, gen=None):
    """
    连续点赞（带抖动）。所有参数默认从运行配置读取（启动时已锁定）：
      like_taps_per_batch / like_jitter_px / like_tap_interval / like_check_every_n
    加强点：
      · 每次点击前检查 commenting / pause_like，命中立即中断本批
      · 每 like_check_every_n 次点击做一次完整房间审查，
        连续 LIKE_MISS_CONFIRM 次判为「已离开直播间」→ 立刻停点赞并主动请求重进
    """
    if not serial:
        serial = getattr(d, "serial", None) or "unknown"
    count = int(count if count is not None
                else cfg("like_taps_per_batch", TAP_COUNT_PER_BATCH))
    jitter = int(jitter if jitter is not None
                 else cfg("like_jitter_px", JITTER_PX))
    base_delay = float(base_delay if base_delay is not None
                       else cfg("like_tap_interval", BASE_DELAY))
    check_every = int(cfg("like_check_every_n", LIKE_CHECK_EVERY_N_TAPS) or 0)
    ctrl = get_device_ctrl(serial)
    commenting_event = ctrl.get("commenting")
    pause_like_event = ctrl.get("pause_like")

    try:
        w, h = d.window_size()
    except Exception:
        w, h = (1080, 1920)
    cx, cy = int(w * 0.5), int(h * 0.3)
    coords = []
    miss_streak = 0
    for i in range(count):
        # 停止优先：一旦收到停止指令（或回合已切换）立即结束本批，不再继续点击
        if run_cancelled(gen):
            log_for(serial, f"收到停止指令，点赞批次中断（已点击 {len(coords)} 次）")
            break
        try:
            reason = None
            if commenting_event and commenting_event.is_set():
                reason = "正在发送评论"
            elif pause_like_event and pause_like_event.is_set():
                reason = "已离开直播间 / 正在重新进入"
            if reason:
                log_for(serial, f"点赞被中断（{reason}），本批次已点击 {len(coords)} 次，退出批次")
                break
        except Exception:
            pass

        # ---- 点赞批次内即时复查：不等审核间隔到点的监测线程 ----
        if check_every and i > 0 and i % check_every == 0:
            try:
                verdict, desc, _ = audit_room_state(
                    d, target_keyword(), require_keyword=False)
                if verdict == "room":
                    miss_streak = 0
                elif verdict == "unknown":
                    log_for(serial, f"点赞内即时审查未能取证：{desc}")
                else:
                    miss_streak += 1
                    log_for(serial, f"点赞内即时审查异常（{miss_streak}/{LIKE_MISS_CONFIRM}）：{desc}")
                    if miss_streak >= LIKE_MISS_CONFIRM:
                        signal_reenter(serial, "点赞过程中审查确认已离开直播间")
                        log_for(serial, f"点赞被中断（已离开直播间），本批次已点击 {len(coords)} 次")
                        break
            except Exception as e:
                log_for(serial, f"点赞内即时审查异常: {e}")

        x = cx + random.randint(-jitter, jitter)
        y = cy + random.randint(-jitter, jitter)
        try:
            d.click(x, y)
            coords.append((x, y))
        except Exception as e:
            log_for(serial, f"点击异常: {e}")
        if not sleep_interruptible(base_delay + random.random() * base_delay):
            log_for(serial, f"收到停止指令，点赞批次中断（已点击 {len(coords)} 次）")
            break
    return coords


def check_resting_for_device(d):
    """检测是否出现"休息一下"提示（toast 或文本/描述节点）"""
    try:
        if hasattr(d, "toast"):
            try:
                msg = d.toast.get_message(0.5)
                if msg and any(k in msg for k in REST_TEXT_KEYWORDS):
                    log_for(d.serial, f"检测到 toast: {msg}")
                    return True
            except Exception:
                pass
    except Exception:
        pass

    for kw in REST_TEXT_KEYWORDS:
        try:
            if d(text=kw).exists(timeout=0.4) or d(textContains=kw).exists(timeout=0.4):
                log_for(d.serial, f"检测到文本: {kw}")
                return True
            if d(description=kw).exists(timeout=0.4) or d(descriptionContains=kw).exists(timeout=0.4):
                log_for(d.serial, f"检测到描述: {kw}")
                return True
        except Exception:
            pass
    return False


# ============================================================
# 五、页面状态判断与直播入口
# ============================================================

def _try_click_live_entrance(d, w, h, serial):
    """
    点击抖音首页的"直播"入口。
    加强：每次点击后用页面状态判定确认是否真的到了直播相关页面，
    防止坐标点击落到视频流/其他入口后误以为已进入直播页。
    """
    entered_states = ("live_recommend", "live_room_target", "live_room_other")
    candidates = [
        lambda: d(text="直播").click_exists(timeout=1.2),
        lambda: d(textContains="直播").click_exists(timeout=0.8),
        lambda: d(description="直播").click_exists(timeout=0.8),
        lambda: d(descriptionContains="直播").click_exists(timeout=0.8),
        lambda: d(text="LIVE").click_exists(timeout=0.8),
        lambda: d(description="LIVE").click_exists(timeout=0.8),
        lambda: d(descriptionContains="LIVE").click_exists(timeout=0.8),
    ]
    for fn in candidates:
        try:
            if fn():
                log_for(serial, "通过文本/描述成功点击直播入口")
                time.sleep(2.0)
                state = detect_page_state(d)
                if state in entered_states:
                    log_for(serial, f"点击直播入口后页面状态={state}，确认进入直播相关页面")
                    return True
                log_for(serial, f"点击直播入口后页面状态={state}，继续尝试其他方式")
        except Exception:
            pass

    try_points = [
        (int(w * 0.92), int(h * 0.07)),
        (int(w * 0.90), int(h * 0.08)),
        (int(w * 0.94), int(h * 0.06)),
        (int(w * 0.88), int(h * 0.09)),
        (int(w * 0.85), int(h * 0.07)),
    ]
    for x, y in try_points:
        try:
            log_for(serial, f"尝试坐标点击直播入口: ({x}, {y})")
            d.click(x, y)
            time.sleep(2.0)
            state = detect_page_state(d)
            if state in entered_states:
                log_for(serial, f"坐标点击后页面状态={state}，确认进入直播相关页面")
                return True
            if state not in ("home_feed", "unknown"):
                # 点错进了别的页面（直播间/个人主页等），先按返回避免越点越深
                log_for(serial, f"坐标点击后走丢到「{state}」，按返回键撤销")
                try:
                    d.press("back")
                    time.sleep(1.2)
                except Exception:
                    pass
        except Exception as e:
            log_for(serial, f"坐标点击异常: {e}")
    return False


def _is_target_live_visible(d, keyword):
    """当前屏幕是否可见目标关键词"""
    try:
        if d(textContains=keyword).exists(timeout=0.6):
            return True
        if d(descriptionContains=keyword).exists(timeout=0.5):
            return True
    except Exception:
        pass
    return False


def _is_in_live_room(d):
    """判断当前是否在直播间内"""
    try:
        if d(className="android.widget.EditText").exists(timeout=0.5):
            return True
        if d(textContains="说点什么").exists(timeout=0.4):
            return True
        if d(text="发送").exists(timeout=0.3):
            return True
        if d(descriptionContains="说点什么").exists(timeout=0.3):
            return True
        if d(textContains="人气").exists(timeout=0.3) or d(textContains="在线观众").exists(timeout=0.3):
            return True
        if d(text="获赞").exists(timeout=0.3) and d(text="关注").exists(timeout=0.3) and d(text="粉丝").exists(timeout=0.3):
            return False
    except Exception:
        pass
    return False


def _is_on_profile_page(d):
    """判断当前是否在个人主页"""
    try:
        if (d(text="获赞").exists(timeout=0.4) and
                d(text="关注").exists(timeout=0.3) and
                d(text="粉丝").exists(timeout=0.3)):
            return True
        if d(textContains="抖音号").exists(timeout=0.3):
            return True
    except Exception:
        pass
    return False


def _is_on_live_recommend_page(d):
    """判断当前是否在直播推荐页/直播广场（排除直播间与个人主页）"""
    try:
        if _is_on_profile_page(d) or _is_in_live_room(d):
            return False
    except Exception:
        pass

    # 目标直播卡片本身就可见 → 必定在推荐页
    try:
        if _is_target_live_visible(d, target_keyword()):
            return True
    except Exception:
        pass

    # 直播卡片特征文案
    for kw in ["人在看", "直播中", "更多直播", "直播广场", "正在直播", "精选直播", "进入直播间"]:
        try:
            if d(textContains=kw).exists(timeout=0.3) or d(descriptionContains=kw).exists(timeout=0.3):
                return True
        except Exception:
            pass

    # 顶部 tab 组合特征："直播" + "推荐/关注/同城"
    try:
        has_live = (d(text="直播").exists(timeout=0.3) or
                    d(descriptionContains="直播").exists(timeout=0.3))
        has_tab = (d(text="推荐").exists(timeout=0.3) or
                   d(text="关注").exists(timeout=0.3) or
                   d(text="同城").exists(timeout=0.3))
        if has_live and has_tab:
            return True
    except Exception:
        pass
    return False


def signal_reenter(serial, reason):
    """统一请求重进：立即暂停点赞 + 通知主循环执行恢复流程"""
    ctrl = get_device_ctrl(serial)
    pause_like = ctrl.get("pause_like")
    need_reenter = ctrl.get("need_reenter")
    if pause_like:
        pause_like.set()
    if need_reenter:
        need_reenter.set()
    log_for(serial, f"已置位重进请求（原因：{reason}）")


def _dismiss_popups(d):
    """点击常见弹窗按钮（关闭/跳过/我知道了等）"""
    try:
        for btn in ["关闭", "跳过", "我知道了", "取消", "同意", "允许"]:
            if d(text=btn).exists(timeout=0.4):
                d(text=btn).click()
                time.sleep(0.4)
    except Exception:
        pass


def detect_page_state(d, keyword=None):
    keyword = keyword or target_keyword()
    """
    【页面状态分类】对当前界面做一次快照并归类，供「寻找直播间」阶段防走丢。
    返回状态字符串：
      live_room_target  在目标直播间
      live_room_other   在别的直播间（走丢）
      live_recommend    直播推荐页 / 直播广场（正确页面）
      home_feed         抖音首页视频流（走丢）
      profile           个人主页（走丢）
      live_ended        直播结束 / 加载失败等异常页（走丢）
      outside_douyin    切出了抖音（走丢，不含输入法/系统弹窗）
      unknown           无法取证 / 无法识别（按走丢处理）
    与旧版的区别：旧版寻找阶段只看「关键词是否可见」，看不到就盲滑，
    即使已经滑进了别人直播间 / 首页视频流也继续滑，导致越走越丢。
    """
    ev = _collect_ui_evidence(d, keyword)
    if not ev["ok"]:
        return "unknown"
    joined = " ".join(ev["texts"])
    pkg = ev["package"]

    # 切出抖音（输入法 / 系统弹窗不算）
    if (pkg and pkg != PACKAGE and pkg not in SYSTEM_POPUP_PACKAGES and
            "inputmethod" not in pkg and not pkg.endswith(".ime") and
            not pkg.startswith("com.android.")):
        return "outside_douyin"
    if ev["end_hits"]:
        return "live_ended"
    if ev["profile"]:
        return "profile"

    # 直播间：有评论输入 UI，或（EditText + live activity）
    in_room = ev["has_input_ui"] or (
        MONITOR_USE_ACTIVITY and ev["has_edittext"] and
        "live" in (ev["activity"] or "").lower())
    if in_room:
        if ev["keyword_visible"] and not ev["keyword_on_card"]:
            return "live_room_target"
        return "live_room_other"

    # 直播推荐页 / 广场：卡片特征，或目标关键词卡片可见
    if ev["card_hits"] or (ev["keyword_visible"] and not ev["has_input_ui"]):
        return "live_recommend"

    # 首页视频流：顶部 tab 组合（推荐+关注+同城），或底部导航特征
    if all(t in joined for t in ("推荐", "关注", "同城")):
        return "home_feed"
    if "首页" in joined and ("消息" in joined or "朋友" in joined):
        return "home_feed"
    return "unknown"


def ensure_on_live_recommend(d, serial, w, h, keyword=None):
    keyword = keyword or target_keyword()
    """
    【走丢恢复】把设备带回直播推荐页。
    策略：先按返回键逐级退出（最多 NAV_BACK_MAX 次，每按一次复核一次）；
    返回键无效则重启抖音并重走直播入口（最多 NAV_ENTRANCE_RETRY_MAX 次）。
    返回："ok"（已回推荐页）/ "target_room"（意外已在目标直播间）/ "fail"
    """
    for i in range(1, NAV_BACK_MAX + 1):
        if stop_requested():
            log_for(serial, "收到停止指令，放弃走丢恢复")
            return "fail"
        state = detect_page_state(d, keyword)
        if state == "live_recommend":
            if i > 1:
                log_for(serial, f"走丢恢复成功：已回到直播推荐页（按了 {i-1} 次返回键）")
            return "ok"
        if state == "live_room_target":
            log_for(serial, "走丢恢复：发现已在目标直播间")
            return "target_room"
        if state == "live_room_other":
            log_for(serial, f"走丢恢复：在别人直播间内，按返回键退出（{i}/{NAV_BACK_MAX}）")
        else:
            if state == "unknown":
                # 可能是瞬时取证失败，先复核一次，避免误按返回键（在推荐页按返回可能退出抖音）
                time.sleep(1.2)
                state = detect_page_state(d, keyword)
                if state == "live_recommend":
                    return "ok"
                if state == "live_room_target":
                    return "target_room"
            log_for(serial, f"走丢恢复：当前页面状态={state}，按返回键（{i}/{NAV_BACK_MAX}）")
        try:
            d.press("back")
        except Exception as e:
            log_for(serial, f"走丢恢复按返回键异常: {e}")
        time.sleep(1.6)

    # 返回键无效：重启抖音重走直播入口
    for r in range(1, NAV_ENTRANCE_RETRY_MAX + 1):
        log_for(serial, f"走丢恢复：返回键无效，重启抖音重走直播入口（第 {r}/{NAV_ENTRANCE_RETRY_MAX} 次）")
        try:
            d.press("home")
            time.sleep(0.6)
            d.app_stop(PACKAGE)
            time.sleep(1.0)
            d.app_start(PACKAGE)
            time.sleep(5.5)
            _dismiss_popups(d)
        except Exception as e:
            log_for(serial, f"走丢恢复重启抖音异常: {e}")
        if _try_click_live_entrance(d, w, h, serial):
            time.sleep(2.0)
            state = detect_page_state(d, keyword)
            if state == "live_recommend":
                log_for(serial, "走丢恢复成功：重启后已回到直播推荐页")
                return "ok"
            if state == "live_room_target":
                return "target_room"
            if state == "live_room_other":
                try:
                    d.press("back")
                    time.sleep(1.6)
                except Exception:
                    pass
                if detect_page_state(d, keyword) == "live_recommend":
                    return "ok"
    log_for(serial, "走丢恢复失败：多次尝试后仍未回到直播推荐页")
    return "fail"


def _collect_ui_evidence(d, keyword):
    """
    【审查取证】一次性 dump 当前界面，收集全部判定证据。
    只做一次 dump，所有证据来自同一时刻的快照，避免多次 RPC 期间界面变化
    导致「前一个条件看的是旧页面、后一个条件看的是新页面」的矛盾判定。
    """
    ev = {
        "ok": False, "xml": "", "texts": [], "package": "", "activity": "",
        "has_edittext": False, "has_input_ui": False,
        "room_hits": [], "leave_hits": [], "card_hits": [], "end_hits": [],
        "profile": False, "keyword_visible": False, "keyword_on_card": False,
        "extra_hit": None, "score": 0, "reasons": [], "hard_leave": None,
    }
    try:
        xml = d.dump_hierarchy()
    except Exception as e:
        ev["reasons"].append(f"界面快照失败:{type(e).__name__}")
        return ev
    if not xml:
        ev["reasons"].append("界面快照为空")
        return ev
    ev["ok"] = True
    ev["xml"] = xml

    try:
        texts = re.findall(r'text="([^"]*)"', xml) + re.findall(r'content-desc="([^"]*)"', xml)
        ev["texts"] = [t.strip() for t in texts if t and t.strip()]
    except Exception:
        ev["texts"] = []
    joined = " ".join(ev["texts"])

    # 顶层应用信息（app_current 失败时从层级根节点 package 兜底）
    try:
        cur = d.app_current() or {}
        ev["package"] = cur.get("package") or ""
        ev["activity"] = cur.get("activity") or ""
    except Exception:
        pass
    if not ev["package"]:
        # 层级里可能混入输入法/悬浮窗等多个窗口，优先认抖音包，避免误判「切出抖音」
        pkgs = re.findall(r'package="([^"]+)"', xml)
        if PACKAGE in pkgs:
            ev["package"] = PACKAGE
        elif pkgs:
            ev["package"] = pkgs[0]

    ev["has_edittext"] = "android.widget.EditText" in xml
    ev["has_input_ui"] = (any(m in joined for m in ROOM_INPUT_MARKERS) or
                          (ev["has_edittext"] and "发送" in joined))

    def hits(markers):
        return [m for m in markers if m in joined]

    ev["room_hits"] = hits(ROOM_MARKERS)
    ev["leave_hits"] = hits(LEAVE_MARKERS)
    ev["card_hits"] = hits(CARD_MARKERS)
    ev["end_hits"] = hits(ROOM_END_MARKERS)
    prof = hits(PROFILE_MARKERS)
    ev["profile"] = ("抖音号" in prof) or ("获赞" in prof and "粉丝" in prof)

    kw_list = [keyword] + [k for k in MONITOR_EXTRA_KEYWORDS if k]
    for k in kw_list:
        if k and k in joined:
            ev["keyword_visible"] = True
            if k != keyword:
                ev["extra_hit"] = k
            break
    # 房间内有评论输入控件时，关键词视为房间标题；否则若同屏有直播卡片，视为卡片标题
    ev["keyword_on_card"] = bool(ev["card_hits"] and ev["keyword_visible"] and
                                 not ev["has_input_ui"])
    return ev


def audit_room_state(d, keyword, require_keyword=None):
    """
    【严格审查】判定当前是否仍在【目标】直播间。
    require_keyword=None 时沿用全局配置；点赞内即时复查会传 False，
    只审「是否还在直播间」，避免标题被弹幕短暂遮挡时误触发重进。

    与旧版区别：旧版只要「任意一个 EditText」+「关键词可见」就判定在房间，
    而推荐页/搜索页也有 EditText、推荐页直播卡片标题也含关键词 → 明明已离开却被判正常。
    新版先取完整证据，再做硬否决 + 多证据打分，任一单独证据都不足以判定「在房间」。

    返回 (verdict, desc, ev)：verdict ∈ {"room", "left", "unknown"}
    """
    if require_keyword is None:
        require_keyword = REQUIRE_TARGET_KEYWORD_IN_MONITOR
    score_min = int(cfg("audit_score_min", ROOM_SCORE_MIN))
    ev = _collect_ui_evidence(d, keyword)
    if not ev["ok"]:
        return "unknown", "界面快照获取失败（u2 服务/连接异常），需连续复审", ev

    joined = " ".join(ev["texts"])
    score = 0
    reasons = ev["reasons"]

    # ---------- 第一步：硬否决（出现即明确不在目标直播间） ----------
    pkg = ev["package"]
    # 系统弹窗 / 输入法窗口不算切出抖音；且即使包名异常，只要直播间证据充分也不否决
    pkg_mismatch = bool(pkg and pkg != PACKAGE and
                        pkg not in SYSTEM_POPUP_PACKAGES and
                        "inputmethod" not in pkg and not pkg.endswith(".ime") and
                        not pkg.startswith("com.android."))
    if ev["end_hits"]:
        ev["hard_leave"] = f"出现直播结束/异常提示 {ev['end_hits']}"
    elif ev["profile"]:
        ev["hard_leave"] = "误入个人主页"
    elif ev["card_hits"] and not ev["has_input_ui"]:
        # 关键修复：推荐页直播卡片（含目标关键词）不再被误判为目标直播间
        ev["hard_leave"] = f"已回到直播推荐页/广场（卡片特征 {ev['card_hits'][:4]}，且无直播间评论输入框）"
    elif ("推荐" in joined and "关注" in joined and "同城" in joined and
          not ev["has_input_ui"]):
        ev["hard_leave"] = "已回到抖音首页（顶部 tab 组合，且无直播间评论输入框）"
    elif MONITOR_STRICT_INPUT and not ev["has_edittext"] and not ev["has_input_ui"]:
        # 有「说点什么」等输入提示时，即使控件是自定义 View 也不硬否决
        ev["hard_leave"] = "直播间评论输入框与提示文案均缺失（不在直播间）"

    # ---------- 第二步：正向证据打分 ----------
    if MONITOR_USE_ACTIVITY and "live" in ev["activity"].lower():
        score += 4
        reasons.append("activity含live +4")
    if ev["has_edittext"]:
        score += 3
        reasons.append("EditText +3")
    if any(m in joined for m in ROOM_INPUT_MARKERS):
        score += 3
        reasons.append("评论框文案 +3")
    if "发送" in joined:
        score += 2
        reasons.append("发送按钮 +2")
    strong = [m for m in ("在线观众", "人气榜", "小时榜", "贡献榜", "清屏", "公屏",
                          "弹幕", "粉丝团", "福袋", "连麦", "送出", "礼物", "购物车")
              if m in joined]
    if strong:
        score += 2
        reasons.append(f"房间独有控件{strong[:3]} +2")
    if ev["keyword_visible"] and not ev["keyword_on_card"]:
        score += 2
        reasons.append("房间标题关键词 +2")
    elif ev["keyword_on_card"]:
        score -= 2
        reasons.append("关键词疑似直播卡片标题 -2")
    if ev["card_hits"]:
        score -= 3
        reasons.append(f"同屏存在卡片特征{ev['card_hits'][:3]} -3")
    ev["score"] = score

    # ---------- 第三步：综合判定 ----------
    if ev["hard_leave"]:
        verdict, desc = "left", ev["hard_leave"]
    elif pkg_mismatch and score < score_min:
        verdict = "left"
        desc = f"当前已切出抖音（{pkg}）且直播间证据不足（{score}/{score_min} 分）"
    elif score < score_min:
        verdict = "left"
        desc = f"直播间证据不足（{score}/{score_min} 分）"
    elif require_keyword and not (ev["keyword_visible"] and
                                  not ev["keyword_on_card"]):
        verdict = "left"
        desc = "在直播间但目标关键词（房间标题）不可见，疑似串房或标题被遮挡"
    else:
        verdict, desc = "room", "仍在目标直播间"

    if MONITOR_DEBUG_DETAIL:
        desc += (f" || 审查: pkg={ev['package'] or '?'} act={ev['activity'] or '?'} "
                 f"EditText={ev['has_edittext']} 输入控件={ev['has_input_ui']} "
                 f"房间特征={ev['room_hits'][:6]} 离开特征={ev['leave_hits'][:6]} "
                 f"卡片={ev['card_hits'][:4]} 结束提示={ev['end_hits'][:3]} "
                 f"关键词={ev['keyword_visible']}{'(卡片)' if ev['keyword_on_card'] else ''} "
                 f"得分={score}/{score_min} 依据={reasons} -> {verdict}")
    return verdict, desc, ev


def _check_room_state(d, keyword):
    """兼容旧接口：返回 (是否仍在目标直播间, 带审查报告的状态描述)"""
    verdict, desc, _ = audit_room_state(d, keyword)
    return (verdict == "room"), desc


def _strictly_in_live_room(d):
    """
    严格判断「是否处在某个直播间内」（不校验是不是目标房间）。
    供进房确认流程使用：旧 _is_in_live_room 只要看到一个 EditText 就返回 True，
    而推荐页/搜索页也有输入框，会把「还停在推荐页」误当成「已进直播间」，
    进而在推荐页直接开始点赞。这里统一改用完整审查。
    """
    try:
        verdict, _, _ = audit_room_state(d, target_keyword(), require_keyword=False)
        return verdict == "room"
    except Exception:
        return False


def _get_keyword_element_bounds(d, keyword):
    """查找关键词对应元素的 bounds"""
    candidates = []
    try:
        for sel in [d(textContains=keyword), d(descriptionContains=keyword)]:
            if not sel.exists(timeout=0.5):
                continue
            try:
                count = min(6, sel.count if hasattr(sel, "count") else 3)
                for i in range(count):
                    try:
                        el = sel[i] if hasattr(sel, "__getitem__") else sel
                        info = el.info
                        bounds = info.get("bounds")
                        if not bounds:
                            continue
                        if isinstance(bounds, str):
                            nums = list(map(int, re.findall(r"\d+", bounds)))
                            if len(nums) >= 4:
                                left, top, right, bottom = nums[0], nums[1], nums[2], nums[3]
                            else:
                                continue
                        else:
                            left = bounds.get("left", 0)
                            top = bounds.get("top", 0)
                            right = bounds.get("right", 0)
                            bottom = bounds.get("bottom", 0)
                        width, height = right - left, bottom - top
                        if width < 10 or height < 5:
                            continue
                        candidates.append({
                            "left": left, "top": top, "right": right, "bottom": bottom,
                            "cx": (left + right) // 2, "cy": (top + bottom) // 2,
                            "w": width, "h": height, "area": width * height,
                        })
                    except Exception:
                        continue
            except Exception:
                try:
                    bounds = sel.info.get("bounds")
                    if bounds:
                        if isinstance(bounds, dict):
                            left = bounds.get("left", 0)
                            top = bounds.get("top", 0)
                            right = bounds.get("right", 0)
                            bottom = bounds.get("bottom", 0)
                        else:
                            nums = list(map(int, re.findall(r"\d+", str(bounds))))
                            if len(nums) < 4:
                                continue
                            left, top, right, bottom = nums[0], nums[1], nums[2], nums[3]
                        width, height = right - left, bottom - top
                        if width >= 10 and height >= 5:
                            candidates.append({
                                "left": left, "top": top, "right": right, "bottom": bottom,
                                "cx": (left + right) // 2, "cy": (top + bottom) // 2,
                                "w": width, "h": height, "area": width * height,
                            })
                except Exception:
                    pass
    except Exception:
        pass

    if not candidates:
        return None

    def score(c):
        mid_dist = abs(c["cy"] - (d.window_size()[1] // 2 if hasattr(d, "window_size") else 960))
        return c["area"] - mid_dist * 2
    candidates.sort(key=score, reverse=True)
    return candidates[0]


def _click_keyword_element(d, keyword):
    """直接点击关键词控件本身（不依赖坐标推算，兼容标题/头像等各种卡片布局）"""
    for sel in (d(textContains=keyword), d(descriptionContains=keyword)):
        try:
            if sel.exists(timeout=0.8):
                sel.click()
                return True
        except Exception:
            pass
    return False


def _verify_after_room_click(d, keyword):
    """
    点击封面后的落点判定。返回：
      target      已进入目标直播间
      other_room  进了别人直播间（已自动按返回键撤销）
      profile     误入个人主页（已自动按返回键撤销）
      recommend   仍在直播推荐页
      unknown     页面状态不明确（不视为成功，防止误点赞）
    """
    time.sleep(2.8)
    if _is_on_profile_page(d):
        try:
            d.press("back")
            time.sleep(1.5)
        except Exception:
            pass
        return "profile"
    for _ in range(2):
        if _strictly_in_live_room(d):
            if _is_target_live_visible(d, keyword):
                return "target"
            try:
                d.press("back")
                time.sleep(1.8)
            except Exception:
                pass
            return "other_room"
        time.sleep(1.5)
    try:
        st = detect_page_state(d, keyword)
        if st == "live_room_target":
            return "target"
        if st == "live_room_other":
            try:
                d.press("back")
                time.sleep(1.5)
            except Exception:
                pass
            return "other_room"
        if st == "profile":
            try:
                d.press("back")
                time.sleep(1.5)
            except Exception:
                pass
            return "profile"
        if st == "live_recommend":
            return "recommend"
    except Exception:
        pass
    return "unknown"


def _click_target_live(d, keyword, serial, w, h):
    """点击关键词所在的直播封面进入直播间"""
    # ---- 策略 0：直接点击关键词控件本身（最可靠，修复方形头像布局点不进的问题）----
    try:
        if _click_keyword_element(d, keyword):
            log_for(serial, "策略0：直接点击关键词控件本身")
            v = _verify_after_room_click(d, keyword)
            if v == "target":
                log_for(serial, "已确认进入【目标】直播间")
                return True
            log_for(serial, f"策略0未进入目标（落点={v}），继续尝试其他方式")
    except Exception as e:
        log_for(serial, f"策略0异常: {e}")

    # ---- 策略 0.5：点击「进入直播间 / 观看直播」按钮（如有）----
    try:
        for btn_text in ("进入直播间", "观看直播"):
            btn = d(textContains=btn_text)
            if btn.exists(timeout=0.5):
                log_for(serial, f"发现「{btn_text}」按钮，尝试点击")
                btn.click()
                v = _verify_after_room_click(d, keyword)
                if v == "target":
                    log_for(serial, "已确认进入【目标】直播间")
                    return True
                log_for(serial, f"按钮点击未进入目标（落点={v}）")
                break
    except Exception as e:
        log_for(serial, f"按钮点击异常: {e}")

    # ---- 策略 1：按关键词元素 bounds 推算封面点击点 ----
    bounds = _get_keyword_element_bounds(d, keyword)
    click_points = []
    if bounds:
        bx, by = bounds["cx"], bounds["cy"]
        offset_up = max(90, min(220, bounds["h"] * 3 + 60))
        offset_x = max(20, bounds["w"] // 4)
        click_points = [
            (min(w - 20, bx + offset_x), max(80, by - offset_up)),
            (bx, max(80, by - offset_up - 40)),
            (min(w - 20, bx + offset_x // 2), max(80, by - offset_up // 2)),
        ]
        # 方形元素（w≈h）多为头像/名称区，不是标题：补充元素中心与右侧点击点
        if max(bounds["w"], bounds["h"]) > 0 and \
                min(bounds["w"], bounds["h"]) / max(bounds["w"], bounds["h"]) > 0.6:
            log_for(serial, "关键词元素近似方形（头像/名称区），补充元素中心与右侧点击点")
            click_points = [
                (bx, by),
                (min(w - 20, bx + bounds["w"] // 2 + 30), by),
                (min(w - 20, bx + offset_x), max(80, by - offset_up)),
            ] + click_points
        log_for(serial, f"定位到关键词元素 bounds={bounds}，计算封面点击点: {click_points[0]}")
    else:
        log_for(serial, "未获取到关键词元素精确位置，使用屏幕中部偏上作为兜底")
        click_points = [(int(w * 0.50), int(h * 0.36)), (int(w * 0.50), int(h * 0.42))]

    for idx, (tx, ty) in enumerate(click_points):
        tx = max(30, min(w - 30, tx))
        ty = max(60, min(h - 120, ty))
        try:
            log_for(serial, f"识别到目标「{keyword}」，第 {idx+1} 次点击封面区域进入: ({tx}, {ty})")
            d.click(tx, ty)
            v = _verify_after_room_click(d, keyword)
            if v == "target":
                log_for(serial, "已确认进入【目标】直播间")
                return True
            if v in ("profile", "other_room"):
                log_for(serial, f"点击落点={v}，已按返回撤销，尝试下一个点击点")
                continue
            if v == "recommend" and _is_target_live_visible(d, keyword):
                log_for(serial, "仍在直播广场，尝试下一个点击点")
                continue
            log_for(serial, f"页面状态不明确（落点={v}），不视为成功进入目标（防止误点赞）")
        except Exception as e:
            log_for(serial, f"点击异常: {e}")
    # 兜底：确认已退回推荐页，避免把走丢状态带回寻找循环
    try:
        st = detect_page_state(d, keyword)
        if st in ("live_room_other", "live_room_target"):
            log_for(serial, f"点击流程结束后仍在直播间（{st}），按返回键退出")
            d.press("back")
            time.sleep(1.5)
    except Exception:
        pass
    log_for(serial, "所有封面点击点均未成功进入目标直播间")
    return False


def swipe_and_find_target_live(d, serial, w, h, keyword, max_attempts=None, tag=""):
    """
    在直播推荐页循环上滑寻找目标关键词，发现后点击进入目标直播间。
    初始进入、以及掉线后重启抖音按原逻辑重新搜索，都走此函数。

    【防走丢核心】每次滑动前先做页面状态判定：
      · 已在目标直播间        → 直接成功返回
      · 误入别人直播间        → 立即按返回退出（不滑动、不点赞），回推荐页继续找
      · 误入首页视频流/个人主页/异常页/切出抖音 → 执行「走丢恢复」流程回推荐页
      · 直播推荐页（正常）    → 寻找关键词、点击进入，找不到则滑动
      · 恢复连续失败          → 终止寻找（绝不在非推荐页继续盲滑）
    """
    attempts = int(max_attempts or cfg("max_swipe_attempts", MAX_SWIPE_ATTEMPTS))
    recover_fail_streak = 0
    click_fail_streak = 0   # 看到目标但连续点击失败次数（失败时先重试，不滑动，防止把卡片滑走）
    for attempt in range(1, attempts + 1):
        if stop_requested():
            log_for(serial, f"{tag}收到停止指令，终止寻找直播间")
            return False
        # ---- 每次滑动前做页面状态判定，防止走丢后继续盲滑 ----
        state = "unknown"
        if NAV_STATE_CHECK_EVERY_SWIPE:
            try:
                state = detect_page_state(d, keyword)
            except Exception as e:
                log_for(serial, f"{tag}页面状态判定异常: {e}")
                state = "unknown"

        if state == "live_room_target":
            log_for(serial, f"{tag}状态判定：已在目标直播间内，停止寻找")
            return True
        if state in ("live_room_other", "live_ended", "profile"):
            log_for(serial, f"{tag}状态判定：走丢到「{state}」，按返回键退出")
            try:
                d.press("back")
                time.sleep(1.6)
            except Exception:
                pass
            continue
        if state in ("home_feed", "outside_douyin", "unknown"):
            log_for(serial, f"{tag}状态判定：走丢到「{state}」，执行走丢恢复流程")
            r = ensure_on_live_recommend(d, serial, w, h, keyword)
            if r == "target_room":
                return True
            if r == "fail":
                recover_fail_streak += 1
                log_for(serial, f"{tag}走丢恢复失败（连续第 {recover_fail_streak}/{NAV_RECOVER_FAIL_LIMIT} 次）")
                if recover_fail_streak >= NAV_RECOVER_FAIL_LIMIT:
                    log_for(serial, f"{tag}连续多次走丢恢复失败，终止本轮寻找")
                    return False
            else:
                recover_fail_streak = 0
                log_for(serial, f"{tag}走丢恢复成功，回到直播推荐页继续寻找")
            continue

        # ---- 正常在直播推荐页：寻找并点击目标 ----
        recover_fail_streak = 0
        try:
            has_target = _is_target_live_visible(d, keyword)
        except Exception:
            has_target = False

        if has_target:
            log_for(serial, f"{tag}第 {attempt}/{attempts} 次：屏幕出现目标「{keyword}」，准备点击进入")
            ok = _click_target_live(d, keyword, serial, w, h)
            if ok:
                click_fail_streak = 0
                time.sleep(1.0)
                try:
                    st = detect_page_state(d, keyword)
                except Exception:
                    st = "unknown"
                if st == "live_room_target":
                    log_for(serial, f"{tag}已成功进入【目标】直播间，停止寻找")
                    return True
                if st == "live_room_other":
                    log_for(serial, f"{tag}进了非目标直播间，立即返回（不点赞），继续滑动寻找")
                    try:
                        d.press("back")
                        time.sleep(1.5)
                    except Exception:
                        pass
            else:
                click_fail_streak += 1
                if CLICK_FAIL_KILL_RESTART and click_fail_streak <= CLICK_FAIL_RESTART_LIMIT:
                    # 按用户策略：看到目标却点不进 → 直接杀掉抖音后台，重启重走入口
                    log_for(serial, f"{tag}看到目标「{keyword}」但点击失败（第 {click_fail_streak} 次），"
                                    f"杀掉后台重新来一遍")
                    try:
                        d.press("home")
                        time.sleep(0.6)
                        d.app_stop(PACKAGE)   # 强制结束抖音进程，清理后台
                        time.sleep(1.5)
                        d.app_start(PACKAGE)
                        time.sleep(5.5)
                        _dismiss_popups(d)
                        _try_click_live_entrance(d, w, h, serial)
                    except Exception as e:
                        log_for(serial, f"{tag}杀后台重启异常: {e}")
                    continue
                if click_fail_streak < CLICK_FAIL_BEFORE_SWIPE:
                    log_for(serial, f"{tag}点击进入失败（连续 {click_fail_streak}/{CLICK_FAIL_BEFORE_SWIPE}），"
                                    f"不滑动，原地重试点击")
                    time.sleep(1.2)
                    continue
                log_for(serial, f"{tag}连续 {CLICK_FAIL_BEFORE_SWIPE} 次点击失败，滑动换一批卡片")
                click_fail_streak = 0
        else:
            click_fail_streak = 0
            log_for(serial, f"{tag}第 {attempt}/{attempts} 次：未发现目标关键词，仅滑动，不点击")

        try:
            sx = int(w * 0.5) + random.randint(-12, 12)
            sy = int(h * SWIPE_START_Y_RATIO)
            ey = int(h * SWIPE_END_Y_RATIO)
            d.swipe(sx, sy, sx, ey, duration=SWIPE_DURATION)
        except Exception as e:
            log_for(serial, f"{tag}上滑异常: {e}")
        time.sleep(SWIPE_WAIT + random.uniform(0.15, 0.45))
    return False


def cleanup_douyin_and_background(d, serial):
    """
    退出抖音并清理后台：
      1) 回桌面 → app_stop 强制停止抖音 → am force-stop 二次确认
      2) 打开最近任务页，点击「清除全部 / 全部关闭 / 一键清理」等按钮
      3) 找不到按钮时兜底：点底部一键清理区域 + 上滑关闭卡片
      4) 回桌面，等待后续按原逻辑重新启动抖音
    """
    # 1) 退出并杀掉抖音进程
    try:
        d.press("home")
        time.sleep(CLEANUP_STEP_WAIT)
    except Exception as e:
        log_for(serial, f"返回桌面异常: {e}")
    try:
        d.app_stop(PACKAGE)
        log_for(serial, "已退出并强制停止抖音（app_stop）")
    except Exception as e:
        log_for(serial, f"停止抖音异常: {e}")
    try:
        d.shell(f"am force-stop {PACKAGE}")
    except Exception:
        pass
    time.sleep(CLEANUP_STEP_WAIT)

    if not CLEAR_BACKGROUND_ON_REENTER:
        log_for(serial, "按配置跳过最近任务清理（仅强制停止抖音）")
        return

    # 2) 打开最近任务页
    try:
        d.press("recent")
        log_for(serial, "已打开最近任务页，准备清理后台")
    except Exception as e:
        log_for(serial, f"打开最近任务失败: {e}")
        return
    time.sleep(RECENT_OPEN_WAIT)

    # 3) 优先点击厂商的一键清理按钮
    cleared = False
    for kw in RECENT_CLEAR_KEYWORDS:
        try:
            if d(textContains=kw).exists(timeout=0.4):
                log_for(serial, f"找到清理按钮「{kw}」，点击清理后台")
                d(textContains=kw).click()
                cleared = True
                break
            if d(descriptionContains=kw).exists(timeout=0.3):
                log_for(serial, f"找到清理按钮（描述）「{kw}」，点击清理后台")
                d(descriptionContains=kw).click()
                cleared = True
                break
        except Exception:
            pass

    if not cleared:
        log_for(serial, "未识别到清理按钮，尝试底部一键清理区域 / 上滑关闭卡片")
        try:
            w, h = d.window_size()
            d.click(int(w * 0.5), int(h * 0.93))
            time.sleep(CLEANUP_STEP_WAIT)
            for _ in range(RECENT_SWIPE_TIMES):
                d.swipe(int(w * 0.5), int(h * 0.62), int(w * 0.5), int(h * 0.15), duration=0.3)
                time.sleep(0.4)
        except Exception as e:
            log_for(serial, f"兜底清理异常: {e}")
    time.sleep(CLEANUP_STEP_WAIT)

    # 4) 回桌面
    try:
        d.press("home")
        time.sleep(CLEANUP_STEP_WAIT)
    except Exception as e:
        log_for(serial, f"清理后返回桌面异常: {e}")
    log_for(serial, "后台清理完成，准备重新启动抖音")


def reconnect_device_after_cleanup(serial, old_d):
    """
    清理后台可能连带杀掉手机端 uiautomator2 服务，故重进前重建连接，
    并把新对象写回 connected_devices，供主循环 / 监测线程 / 排程共同使用。
    """
    try:
        nd = u2.connect(serial)
        nd.serial = serial
        try:
            nd.set_fastinput_ime(True)
        except Exception:
            pass
        with connected_lock:
            connected_devices[serial] = nd
        log_for(serial, "清理后台后已重建 uiautomator2 连接")
        return nd
    except Exception as e:
        log_for(serial, f"重建连接失败，沿用原连接继续尝试: {e}")
        return old_d


def recover_to_target_live_for_device(serial):
    """
    掉线恢复（新逻辑）：
      暂停点赞 → 二次复核 → 退出抖音并清理后台 → 重建 u2 连接 →
      调用 open_search_and_enter_live_for_device 按【原逻辑】重新搜索进入目标直播间 →
      最终确认后由主循环恢复点赞与评论（全局排程不重置、不中断）。
    """
    ctrl = get_device_ctrl(serial)
    pause_like = ctrl.get("pause_like")
    if pause_like:
        pause_like.set()

    if stop_requested():
        log_for(serial, "收到停止指令，取消本次重进恢复")
        return False

    d = get_live_device(serial)
    if not d:
        log_for(serial, "设备对象不可用，本次恢复失败")
        return False

    keyword = target_keyword()

    # 0) 重启前再做多轮完整审查：这一步代价很高（清后台 + 重启），宁可多审几次
    last_desc = ""
    for r in range(1, max(1, RECOVER_VERIFY_ROUNDS) + 1):
        if stop_requested():
            log_for(serial, "收到停止指令，取消本次重进恢复")
            return False
        cur_d = get_live_device(serial) or d
        verdict, desc, _ = audit_room_state(cur_d, keyword)
        log_for(serial, f"重启前复核 {r}/{RECOVER_VERIFY_ROUNDS}：{desc}")
        last_desc = desc
        if verdict == "room":
            log_for(serial, "复核仍在目标直播间，取消本次重进")
            return True
        if r < RECOVER_VERIFY_ROUNDS:
            if not sleep_interruptible(RECOVER_VERIFY_DELAY):
                log_for(serial, "收到停止指令，取消本次重进恢复")
                return False

    if stop_requested():
        log_for(serial, "收到停止指令，取消本次重进恢复")
        return False

    log_for(serial, f"确认已离开目标直播间（{last_desc}），开始恢复流程")
    # 1) 退出抖音 + 清理后台
    cleanup_douyin_and_background(d, serial)
    # 2) 重建连接（后台清理可能连带杀掉手机端 u2 服务）
    d = reconnect_device_after_cleanup(serial, d)
    # 3) 按原逻辑重新进入：重启抖音 → 直播入口 → 滑动找目标 → 点击进入 → 最终确认
    log_for(serial, "重新启动抖音，按原逻辑搜索并进入目标直播间")
    entered = open_search_and_enter_live_for_device(d)
    if not entered:
        log_for(serial, "按原逻辑重新进入目标直播间失败，本次恢复失败")
        return False

    # 4) 重进后做多轮完整审查确认（此处不再强制关键词，进入流程已校验过目标房间）
    last_desc = ""
    for r in range(1, max(1, RECOVER_VERIFY_ROUNDS) + 1):
        verdict, desc, _ = audit_room_state(get_live_device(serial) or d, keyword,
                                            require_keyword=False)
        log_for(serial, f"重进后确认 {r}/{RECOVER_VERIFY_ROUNDS}：{desc}")
        last_desc = desc
        if verdict == "room":
            log_for(serial, "最终确认：已重新进入【目标】直播间，允许恢复点赞/评论")
            return True
        if r < RECOVER_VERIFY_ROUNDS:
            time.sleep(RECOVER_VERIFY_DELAY)
    log_for(serial, f"最终确认失败（{last_desc}），保持暂停点赞，等待下次恢复")
    return False


def live_room_monitor(serial, stop_event):
    """
    独立监测线程：每 audit_interval 秒做一次【完整严格审查】，
    连续 audit_confirm_count 次判为「已离开」才确认掉线并请求重进。
    每次审查都打印完整证据报告；恢复流程结束后立即复审，不再空等下一个 60 秒。
    """
    keyword = target_keyword()
    # 审核参数在启动时已锁定，线程启动时读取一次，运行期间不再变化
    interval = int(cfg("audit_interval", LIVE_ROOM_CHECK_INTERVAL))
    confirm_count = max(1, int(cfg("audit_confirm_count", MISS_CONFIRM_COUNT)))
    confirm_delay = float(cfg("audit_confirm_delay", MISS_CONFIRM_DELAY))
    miss_streak = 0
    was_recovering = False
    next_check_at = time.time() + interval
    log_for(serial, f"直播间监测已启动：每 {interval}s 做一次严格审查；"
                    f"连续 {confirm_count} 次异常才确认掉线")

    while not stop_event.is_set():
        # 短轮询：便于及时响应停止事件、恢复结束后立即复审
        if stop_event.wait(min(1.0, max(0.1, next_check_at - time.time()))):
            break
        ctrl = get_device_ctrl(serial)
        need_reenter = ctrl.get("need_reenter")
        pause_like = ctrl.get("pause_like")
        recovering = bool((need_reenter and need_reenter.is_set()) or
                          (pause_like and pause_like.is_set()))
        if recovering:
            was_recovering = True
            next_check_at = time.time() + 2.0
            continue
        if was_recovering:
            was_recovering = False
            miss_streak = 0
            log_for(serial, "恢复流程结束，立即重新做一次完整审查")
            next_check_at = time.time()
        if time.time() < next_check_at:
            continue

        d = get_live_device(serial)
        if not d:
            next_check_at = time.time() + 5.0
            continue

        try:
            verdict, desc, _ = audit_room_state(d, keyword)
        except Exception as e:
            log_for(serial, f"周期审查异常（不计入掉线次数）: {e}")
            next_check_at = time.time() + confirm_delay
            continue

        if verdict == "room":
            if miss_streak:
                log_for(serial, f"复审恢复正常，异常计数清零：{desc}")
            else:
                log_for(serial, f"周期检测正常：{desc}")
            miss_streak = 0
            next_check_at = time.time() + interval
            continue
        if verdict == "unknown":
            log_for(serial, f"周期审查未能取证（不计入掉线连续次数）：{desc}")
            next_check_at = time.time() + confirm_delay
            continue

        miss_streak += 1
        log_for(serial, f"周期审查异常（{miss_streak}/{confirm_count}）：{desc}")
        if miss_streak >= confirm_count:
            log_for(serial, f"连续 {miss_streak} 次完整审查确认已离开 → 暂停点赞，"
                            f"请求：退出抖音 → 清理后台 → 重启按原逻辑重新进入")
            signal_reenter(serial, "周期监测连续确认已离开目标直播间")
            miss_streak = 0
            was_recovering = True
            next_check_at = time.time() + 2.0
        else:
            next_check_at = time.time() + confirm_delay

    log_for(serial, "直播间监测线程结束")


def open_search_and_enter_live_for_device(d):
    """重启抖音 → 进直播 Tab → 循环上滑寻找目标直播间"""
    serial = d.serial
    try:
        w, h = d.window_size()
    except Exception:
        w, h = (1080, 1920)
    log_for(serial, f"检测到设备屏幕分辨率: {w}x{h}")
    if stop_requested():
        log_for(serial, "收到停止指令，取消启动抖音")
        return False
    log_for(serial, "回到桌面并启动抖音...")
    try:
        d.press("home")
        time.sleep(0.6)
        d.app_stop(PACKAGE)
        d.app_start(PACKAGE)
        if not sleep_interruptible(5.5):
            log_for(serial, "等待抖音启动期间收到停止指令，取消进入直播间")
            return False
    except Exception as e:
        log_for(serial, f"启动抖音异常: {e}")

    if stop_requested():
        log_for(serial, "收到停止指令，取消进入直播间")
        return False
    _dismiss_popups(d)

    log_for(serial, "点击直播入口，进入直播推荐页...")
    entered = _try_click_live_entrance(d, w, h, serial)
    if not entered:
        log_for(serial, "直播入口点击失败，执行走丢恢复流程回到直播推荐页")
        r = ensure_on_live_recommend(d, serial, w, h, target_keyword())
        if r == "target_room":
            log_for(serial, "恢复流程发现已在目标直播间，进入完成")
            return True
        if r == "fail":
            log_for(serial, "无法回到直播推荐页，本次进入失败")
            return False
    else:
        log_for(serial, "已进入直播推荐页相关界面")
    if not sleep_interruptible(2.5):
        log_for(serial, "收到停止指令，取消进入直播间")
        return False

    keyword = target_keyword()
    if _strictly_in_live_room(d) and _is_target_live_visible(d, keyword):
        log_for(serial, "进入后已在目标直播间内，无需再找")
        return True
    if _strictly_in_live_room(d) and not _is_target_live_visible(d, keyword):
        log_for(serial, "进入后已在非目标直播间，返回推荐页再滑动寻找（不会在此点赞）")
        try:
            d.press("back")
            time.sleep(1.8)
        except Exception:
            pass

    # 初始进入与掉线重进共用同一套「上滑找目标 → 点击进入」流程
    found = swipe_and_find_target_live(d, serial, w, h, keyword)

    if found:
        log_for(serial, "目标直播间进入完成，等待稳定")
        if not sleep_interruptible(2.0):
            log_for(serial, "收到停止指令，结束本设备任务")
            return False
        if _is_on_profile_page(d):
            log_for(serial, "意外停在个人主页，返回并判定失败（不会点赞）")
            try:
                d.press("back")
                time.sleep(1.5)
            except Exception:
                pass
            return False
        if _strictly_in_live_room(d) and _is_target_live_visible(d, keyword):
            log_for(serial, "最终确认：在目标直播间，允许后续点赞/评论")
            return True
        log_for(serial, "最终确认失败：不在目标直播间，本设备停止一切操作（包括点赞）")
        return False
    log_for(serial, f"滑动 {int(cfg('max_swipe_attempts', MAX_SWIPE_ATTEMPTS))} 次仍未找到「{keyword}」，本设备停止一切操作（包括点赞）")
    return False


# ============================================================
# 六、发送评论（纯文本，无 AI）
# ============================================================

# ------------------------------------------------------------
# 评论输入通道（不依赖第三方 AdbKeyboard）
#   通道优先级：无障碍 set_text → u2 内置 IME 广播 → 焦点 set_text → 剪贴板粘贴
#   每条通道执行后都读回输入框文本校验，校验不通过才换下一通道；
#   全部失败则放弃本条，绝不在输入框为空的情况下点发送。
# ------------------------------------------------------------
COMMENT_PLACEHOLDER_HINTS = (
    "说点什么", "善语结善缘", "留下你的精彩评论", "写评论", "发一条友善的评论", "有什么想说的",
)
READBACK_UNAVAILABLE_SERIALS = set()      # 读不回输入框文本的设备（降级为信任通道结果）


def _norm_comment_text(s):
    if s is None:
        return ""
    return re.sub(r"\s+", "", str(s))


def _read_comment_box_text(edt):
    """读取输入框文本；读不到返回 None，空白/占位符返回 ''"""
    try:
        t = edt.info.get("text", None)
    except Exception:
        return None
    if t is None:
        return ""
    t = str(t)
    for ph in COMMENT_PLACEHOLDER_HINTS:
        if t.strip().startswith(ph):
            return ""
    return t


def _comment_box_has(edt, target):
    """输入框是否已包含目标文案：True/False，读不到返回 None"""
    cur = _read_comment_box_text(edt)
    if cur is None:
        return None
    n_tgt = _norm_comment_text(target)
    if not n_tgt:
        return False
    return n_tgt in _norm_comment_text(cur)


def _clear_comment_box(d, edt):
    """清空输入框（多条通道轮换前必须先清，避免文案叠加）"""
    for fn in (lambda: edt.clear_text(), lambda: d.clear_text()):
        try:
            fn()
            time.sleep(0.2)
            if not _norm_comment_text(_read_comment_box_text(edt)):
                return True
        except Exception:
            continue
    return False


def _locate_comment_edit(d, serial):
    """定位直播间底部评论输入框，必要时点击唤出"""
    try:
        if d(className="android.widget.EditText").exists(timeout=1.5):
            edt = d(className="android.widget.EditText")
            try:
                edt.click()
            except Exception:
                pass
            time.sleep(0.25)
            return edt
        w, h = d.window_size()
        d.click(int(w * 0.5), int(h * 0.92))
        time.sleep(0.8)
        if d(className="android.widget.EditText").exists(timeout=1.5):
            edt = d(className="android.widget.EditText")
            try:
                edt.click()
            except Exception:
                pass
            time.sleep(0.2)
            return edt
    except Exception as e:
        log_for(serial, f"定位评论输入框异常: {e}")
    return None


def _paste_via_clipboard(d, edt, text, serial):
    try:
        d.set_clipboard(text)
    except Exception as e:
        log_for(serial, f"写入剪贴板失败: {e}")
        return False
    try:
        try:
            bounds = edt.info.get("bounds", None)
        except Exception:
            bounds = None
        if bounds:
            cx = (bounds["left"] + bounds["right"]) // 2
            cy = (bounds["top"] + bounds["bottom"]) // 2
            d.long_click(cx, cy, duration=0.5)
        else:
            w, h = d.window_size()
            d.long_click(int(w * 0.5), int(h * 0.9), duration=0.5)
        time.sleep(0.6)
        if d(text="粘贴").exists(timeout=1.0):
            d(text="粘贴").click()
            time.sleep(0.4)
            return True
        log_for(serial, "长按后未出现「粘贴」菜单")
    except Exception as e:
        log_for(serial, f"剪贴板粘贴流程异常: {e}")
    return False


def _try_input_channel(d, edt, text, serial, name):
    """执行单条输入通道，返回是否声称成功"""
    try:
        if name == "set_text":
            edt.set_text(text)
        elif name == "ime_broadcast":
            d.send_keys(text)               # u2 内置 IME 广播，随 u2 安装，无需第三方 AdbKeyboard
        elif name == "focused_set_text":
            d(focused=True).set_text(text)
        elif name == "clipboard":
            return _paste_via_clipboard(d, edt, text, serial)
        time.sleep(0.35)
        return True
    except Exception as e:
        log_for(serial, f"输入通道[{name}]异常: {e}")
        return False


def _input_comment_verified(d, edt, text, serial):
    """
    按 4 条通道依次输入并读回校验，返回真正生效的通道名；全部失败返回 None。
    调用方拿到 None 时禁止点击发送（防止发空评论）。
    """
    channels = ["set_text", "ime_broadcast", "focused_set_text", "clipboard"]
    readback_ok = serial not in READBACK_UNAVAILABLE_SERIALS

    for name in channels:
        _clear_comment_box(d, edt)
        if not _try_input_channel(d, edt, text, serial, name):
            continue

        if not readback_ok:
            log_for(serial, f"通道[{name}]已执行（本设备读不回文本，直接采信）")
            return name

        state = _comment_box_has(edt, text)
        if state is True:
            log_for(serial, f"通道[{name}]校验通过，输入框已包含目标文案")
            return name
        if state is None:
            readback_ok = False
            READBACK_UNAVAILABLE_SERIALS.add(serial)
            log_for(serial, f"通道[{name}]读不回输入框文本，本设备后续改为采信通道结果")
            return name
        log_for(serial, f"通道[{name}]校验不通过（当前={_read_comment_box_text(edt)!r}），换下一通道")

    log_for(serial, "四条输入通道全部失败")
    return None


def send_comment_once_for_device(d, comment_text):
    """
    发送一条评论。
    comment_text 为必填的评论文案字符串；发送期间暂停点赞。
    """
    serial = getattr(d, "serial", "unknown")

    # 文案为空直接跳过
    if not comment_text:
        log_for(serial, "评论文案为空，跳过本次发送")
        return False

    # 已请求停止则不再发送，避免停止后仍往直播间发评论
    if stop_requested():
        log_for(serial, "收到停止指令，取消本次评论发送")
        return False

    with connected_lock:
        ctrl = device_controls.get(serial)
    commenting_event = ctrl.get("commenting") if ctrl else None

    did_set_event = False
    pause_start_time = None
    try:
        log_for(serial, f"准备发送评论: {comment_text}")

        if commenting_event:
            if not commenting_event.is_set():
                commenting_event.set()
                did_set_event = True
                pause_start_time = time.time()
                log_for(serial, "本次调用设置 commenting 标志，暂停点赞（将在发送前等待 1 秒）")
                time.sleep(1.0)
            else:
                log_for(serial, "commenting 标志已被设置，跳过额外等待（不会重复清理该标志）")
        else:
            log_for(serial, "未能获取到 device control/commenting event，发送时无法暂停点赞")

        edt = _locate_comment_edit(d, serial)
        if edt is None:
            log_for(serial, "未能找到输入框，放弃该次评论")
            return False

        used_channel = _input_comment_verified(d, edt, comment_text, serial)
        if used_channel is None:
            log_for(serial, f"输入通道全部失败，放弃本条评论（不发空评论）: {comment_text}")
            return False
        log_for(serial, f"文案已确认写入输入框（通道={used_channel}）: {comment_text}")

        # 发送前最后复核：IME 偶发清空输入框时不发空评论
        final_state = _comment_box_has(edt, comment_text)
        if final_state is False:
            log_for(serial, "发送前复核发现输入框为空或内容不符，放弃本条")
            return False

        try:
            if d(text="发送").exists(timeout=1):
                d(text="发送").click()
                log_for(serial, "找到并点击了'发送'按钮")
            elif d(descriptionContains="发送").exists(timeout=1):
                d(descriptionContains="发送").click()
                log_for(serial, "找到并点击了描述包含'发送'的按钮")
            else:
                try:
                    d.press("enter")
                    log_for(serial, "未找到发送按钮，使用回车发送")
                except Exception:
                    log_for(serial, "未找到发送按钮且回车失败，发送可能未完成")
        except Exception as e:
            log_for(serial, f"点击发送/回车异常: {e}")
            return False

        log_for(serial, f"已发送评论: {comment_text}")
        return True
    except Exception as e:
        log_for(serial, f"发送评论异常: {e}")
        try:
            ts = int(time.time())
            d.screenshot(f"./{serial}_send_fail_{ts}.png")
            log_for(serial, f"已保存失败截图: ./{serial}_send_fail_{ts}.png")
        except Exception:
            pass
        return False
    finally:
        if commenting_event and did_set_event:
            elapsed = time.time() - (pause_start_time or time.time())
            remaining = 5.0 - elapsed
            if remaining > 0:
                log_for(serial, f"等待剩余暂停时间 {remaining:.2f}s 后恢复点赞")
                time.sleep(remaining)
            try:
                commenting_event.clear()
                log_for(serial, "评论流程结束，已清除 commenting 标志，点赞恢复")
            except Exception as e:
                log_for(serial, f"清除 commenting 标志时异常: {e}")
        elif commenting_event and not did_set_event:
            log_for(serial, "本次调用未设置 commenting 标志，不负责清理该标志")


# ============================================================
# 七、单设备主流程
# ============================================================

def trigger_global_schedule_origin(serial, elapsed):
    """
    进入直播间满 comment_start_delay 秒后触发一次全局排程起点。
    只由设备主循环调用；掉线重进不会重置 start_time，因此节奏不中断。
    """
    global first_comment_time
    delay = float(cfg("comment_start_delay", FIRST_COMMENT_DELAY))
    if elapsed < delay:
        return False
    log_for(serial, f"进入直播间已 {elapsed:.1f}s（配置起评延迟 {delay:g}s），触发全局排程起点")
    with first_comment_lock:
        if not first_comment_event.is_set():
            first_comment_time = time.time()
            first_comment_event.set()
            log_for(serial, f"触发全局排程起点时间戳: {first_comment_time}")
    return True


def run_on_device(serial):
    """
    单台设备主流程：
      1. 连接并注册
      2. 进入目标直播间
      3. 启动监测线程，每 60 秒检测是否仍在目标直播间
      4. 离开则退出抖音、清理后台，再按原逻辑重新搜索进入目标直播间
      5. while 循环：点赞 + 休息检测 + 满 60 秒触发全局排程起点
      6. 重进后继续按原方式点赞 / 评论，排程不重置
    """
    global first_comment_time
    gen = current_generation()
    # 收到停止指令后，排队中的设备不再启动（避免停止后仍去拉起抖音）
    if run_cancelled(gen):
        log_for(serial, "启动前已收到停止指令，跳过本设备")
        return
    try:
        log_for(serial, "开始连接设备...")
        d = u2.connect(serial)
        d.serial = serial
        log_for(serial, "连接成功，准备执行任务")
        try:
            _model = read_device_model(d, serial)
            if _model:
                register_device_model(serial, _model)
                log_for(serial, f"设备机型：{_model}")
        except Exception:
            pass
        try:
            d.set_fastinput_ime(True)
            log_for(serial, "已启用 fast input IME")
        except Exception as e:
            log_for(serial, f"启用 fast input IME 失败: {e}")

        with connected_lock:
            connected_devices[serial] = d
            device_controls[serial] = {
                "commenting": threading.Event(),     # 发送评论时暂停点赞
                "pause_like": threading.Event(),     # 掉线/重进期间暂停点赞
                "need_reenter": threading.Event(),   # 监测线程请求重进
                "monitor_stop": threading.Event(),   # 通知监测线程退出
                "monitor_thread": None,
            }

        if run_cancelled(gen):
            log_for(serial, "连接后收到停止指令，取消进入直播间")
            return

        entered_ok = open_search_and_enter_live_for_device(d)
        if not entered_ok:
            log_for(serial, "未进入目标直播间，本设备停止一切操作（不点赞、不评论）")
            return

        # 进入直播间后启动周期监测线程（每 60 秒检测一次是否仍在目标直播间）
        ctrl = get_device_ctrl(serial)
        stop_event = ctrl.get("monitor_stop")
        if stop_event:
            ctrl["monitor_thread"] = threading.Thread(
                target=live_room_monitor,
                args=(serial, stop_event),
                name=f"live-monitor-{serial}",
                daemon=True,
            )
            ctrl["monitor_thread"].start()

        start_time = time.time()
        first_sent_local = False                    # 本设备是否已触发排程起点
        recover_fail_count = 0
        batch_unknown_streak = 0                    # 连续无法取得界面快照的次数

        # ---- 本轮固定参数：配置在启动时已锁定，循环内只读，不再变化 ----
        like_enabled = bool(cfg("like_enabled", True))
        batch_rest = float(cfg("like_batch_rest", BATCH_SLEEP))
        max_reenter = int(cfg("reenter_max_attempts", MAX_RECOVER_ATTEMPTS) or 0)
        if runtime_config() is not None:
            _minutes = int(cfg("max_runtime_minutes", 0) or 0)
            max_runtime = None if _minutes <= 0 else _minutes * 60
        else:
            max_runtime = MAX_RUNTIME
        if not like_enabled:
            log_for(serial, "配置已锁定：like_enabled=关 → 本轮只维持在线、审核与评论，不点赞")

        while True:
            if run_cancelled(gen):
                log_for(serial, "收到停止指令，结束本设备任务")
                break
            # 清理后台后可能已重建连接，每轮取最新设备对象
            d = get_live_device(serial) or d
            ctrl = get_device_ctrl(serial)
            need_reenter = ctrl.get("need_reenter")
            pause_like = ctrl.get("pause_like")
            if not need_reenter or not pause_like:
                log_for(serial, "设备控制对象缺失，停止本设备任务")
                break

            # ---- 掉线恢复：退出抖音 → 清理后台 → 重启按原逻辑重进 → 继续点赞/评论 ----
            if need_reenter.is_set():
                need_reenter.clear()      # 先清，避免恢复期间的新事件被 finally 误清掉
                log_for(serial, "审查请求重进：暂停点赞，执行『退出抖音 → 清理后台 → 重启按原逻辑搜索进入』")
                ok = False
                try:
                    ok = recover_to_target_live_for_device(serial)
                except Exception as e:
                    log_for(serial, f"恢复流程异常: {e}")

                if ok:
                    need_reenter.clear()
                    pause_like.clear()
                    recover_fail_count = 0
                    log_for(serial, "重进成功，按原方式继续点赞与评论（全局排程不重置、不中断）")
                    continue

                recover_fail_count += 1
                log_for(serial, f"重进失败（连续第 {recover_fail_count} 次），保持暂停点赞，{RECOVER_RETRY_WAIT}s 后重试")
                if max_reenter and recover_fail_count >= max_reenter:
                    log_for(serial, "达到最大重进失败次数，本设备停止一切操作")
                    break
                if not sleep_interruptible(RECOVER_RETRY_WAIT):
                    log_for(serial, "收到停止指令，结束本设备任务")
                    break
                need_reenter.set()      # 下一轮再次尝试恢复
                continue

            # ---- 恢复流程进行中：不点赞，避免在非直播间误点 ----
            if pause_like.is_set():
                if not sleep_interruptible(min(2.0, max(0.5, batch_rest))):
                    log_for(serial, "收到停止指令，结束本设备任务")
                    break
                continue

            # ---- 误入个人主页 → 立即触发恢复流程 ----
            if _is_on_profile_page(d):
                log_for(serial, "检测到在个人主页，停止点赞并触发恢复流程")
                pause_like.set()
                need_reenter.set()
                continue

            # ---- 超时退出（max_runtime 由配置 max_runtime_minutes 换算） ----
            if max_runtime and (time.time() - start_time) > max_runtime:
                log_for(serial, f"达到单设备运行时长上限（{max_runtime / 60:g} 分钟），退出设备循环")
                break

            # ---- 正在发评论则暂停点赞 ----
            commenting_event = ctrl.get("commenting")
            if commenting_event and commenting_event.is_set():
                log_for(serial, "当前正在发送评论，点赞已暂停")
                if not sleep_interruptible(batch_rest):
                    log_for(serial, "收到停止指令，结束本设备任务")
                    break
                continue

            # ---- 点赞关闭：不点赞、不做批次前审查，只维持在线与评论 ----
            # 审核由监测线程按 audit_interval 执行，避免这里高频 dump 界面拖慢设备
            if not like_enabled:
                if not first_sent_local:
                    first_sent_local = trigger_global_schedule_origin(
                        serial, time.time() - start_time)
                if not sleep_interruptible(max(5.0, batch_rest)):
                    log_for(serial, "收到停止指令，结束本设备任务")
                    break
                continue

            # ---- 批次前完整审查：不依赖审核间隔到点，掉线立即停 ----
            try:
                verdict, desc, _ = audit_room_state(
                    d, target_keyword(), require_keyword=False)
                if verdict == "left":
                    log_for(serial, f"批次前审查确认已离开：{desc}")
                    signal_reenter(serial, "批次前审查确认已离开目标直播间")
                    continue
                if verdict == "unknown":
                    batch_unknown_streak += 1
                    log_for(serial, f"批次前审查未能取证（{batch_unknown_streak}/3）：{desc}")
                    if batch_unknown_streak >= 3:
                        signal_reenter(serial, "连续多次无法取得界面快照，疑似 u2 服务异常")
                        batch_unknown_streak = 0
                    elif not sleep_interruptible(batch_rest):
                        log_for(serial, "收到停止指令，结束本设备任务")
                        break
                    continue
                batch_unknown_streak = 0
                log_for(serial, f"批次前审查正常：{desc.split(' || ')[0]}")
            except Exception as e:
                log_for(serial, f"批次前审查异常（继续点赞）: {e}")

            # ---- 执行一批点赞（次数/间隔/抖动/审查频率全部来自锁定配置） ----
            coords = tap_center_with_jitter_for_device(d, serial, gen=gen)
            log_for(serial, f"点赞批次执行，坐标样例: {coords[:3]}... 共 {len(coords)} 次")

            # ---- 休息检测 ----
            if check_resting_for_device(d):
                log_for(serial, "检测到休息提示，停止设备操作")
                break

            # ---- 满 comment_start_delay 后触发全局排程起点 ----
            # 注：不再发送首条评论，仅触发事件让 start_global_scheduler 开始按表发送
            # 掉线重进后不重置该起点 / start_time，保证评论排程按原节奏继续
            if not first_sent_local:
                first_sent_local = trigger_global_schedule_origin(
                    serial, time.time() - start_time)

            if not sleep_interruptible(batch_rest):
                log_for(serial, "收到停止指令，结束本设备任务")
                break

    except Exception as e:
        log_for(serial, f"设备主流程异常: {e}")
    finally:
        ctrl = get_device_ctrl(serial)
        stop_event = ctrl.get("monitor_stop")
        if stop_event:
            stop_event.set()
        monitor_thread = ctrl.get("monitor_thread")
        if monitor_thread and monitor_thread.is_alive():
            monitor_thread.join(timeout=2)
        with connected_lock:
            device_controls.pop(serial, None)
            connected_devices.pop(serial, None)
        log_for(serial, "设备任务结束。")


# ============================================================
# 八、全局排程
# ============================================================

def wait_for_device_recovered(serial, timeout=SCHEDULER_WAIT_RECOVER):
    """排程发送前等待设备完成掉线重进，避免在非直播间误发评论"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if stop_requested():
            return False
        ctrl = get_device_ctrl(serial)
        if not ctrl:
            return False
        reentering = ((ctrl.get("need_reenter") and ctrl["need_reenter"].is_set()) or
                      (ctrl.get("pause_like") and ctrl["pause_like"].is_set()))
        if not reentering:
            return True
        time.sleep(2)
    return False


def comments_enabled():
    """本轮是否允许发送评论（配置 comment_enabled；未锁定时沿用旧常量）"""
    return bool(cfg("comment_enabled", USE_SCRIPT_SCHEDULE))


def preset_schedule_path():
    """预设评论文件路径：配置只允许文件名，目录固定为程序目录"""
    raw = str(cfg("comment_preset_file", os.path.basename(COMMENT_PRESET_FILE)) or "").strip()
    name = os.path.basename(raw) or os.path.basename(COMMENT_PRESET_FILE)
    return os.path.join(BASE_DIR, name)


def comment_rule_path():
    """机型规则文件路径：配置只允许文件名，目录固定为程序目录"""
    raw = str(cfg("comment_preset_file", os.path.basename(COMMENT_RULE_FILE)) or "").strip()
    name = os.path.basename(raw) or os.path.basename(COMMENT_RULE_FILE)
    if name.lower().endswith(".txt"):        # 旧配置值自动迁移到新规则文件
        name = os.path.basename(COMMENT_RULE_FILE)
    elif not name.lower().endswith(".json"):
        name = os.path.splitext(name)[0] + ".json"
    return os.path.join(BASE_DIR, name)


def load_comment_rules(path=None, respect_enabled=True):
    """
    读取评论规则 JSON（schema v2，兼容 v1）：
      {"schema_version": 2,
       "rules": [{"model": "机型", "second": 210, "text": "台词"},
                 {"device": "SN123", "second": 90, "text": "该设备专属台词"}]}
    旧格式 {"model": ..., "minute": 3} 自动换算为 second=180。
    返回规范化后的 [{"model", "device", "second", "text"}]（按秒升序，已过滤非法项）。
    """
    if respect_enabled and not comments_enabled():
        return []
    path = path or comment_rule_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        log_for("scheduler", f"评论规则读取失败（{e}），改用其他排程来源")
        return []

    raw_rules = data.get("rules") if isinstance(data, dict) else data
    if not isinstance(raw_rules, list):
        return []

    rules, bad = [], 0
    for item in raw_rules:
        if not isinstance(item, dict):
            bad += 1
            continue
        if item.get("enabled", True) is False:
            continue
        model = str(item.get("model") or "").strip()
        device = str(item.get("device") or item.get("serial") or "").strip()
        text = str(item.get("text") or item.get("content") or "").strip()
        # 时间：优先 second；旧数据只有 minute，按分钟换算
        try:
            if item.get("second") is not None or item.get("seconds") is not None:
                second = int(float(item.get("second", item.get("seconds"))))
            else:
                second = int(float(item.get("minute", item.get("minutes", 0)))) * 60
        except Exception:
            bad += 1
            continue
        if not (model or device) or not text or second < 0:
            bad += 1
            continue
        # 台词校验：不含表情/波浪号（取消字数上限）
        if EMOJI_RE.search(text) or "~" in text:
            bad += 1
            continue
        rules.append({"model": model, "device": device, "second": second, "text": text})

    if bad:
        log_for("scheduler", f"评论规则中有 {bad} 条无效已跳过（机型/设备为空 · 时间非法 · 含表情）")
    rules.sort(key=lambda r: r["second"])
    return rules


def wait_device_models(serials, timeout=20.0):
    """等待各设备机型就绪（界面启动时已预登记，通常立即返回）"""
    deadline = time.time() + max(0.0, float(timeout))
    while True:
        snapshot = {s: device_model_of(s) for s in serials}
        if all(snapshot.values()) or time.time() >= deadline:
            return snapshot
        if not sleep_interruptible(0.4):
            return snapshot


def build_model_rule_schedule(serials, rules):
    """
    把「机型/设备 → 第几分几秒 → 台词」规则转成排程三元组 (等待秒数, 设备索引, 文案)。
    · 设备专属规则（rule["device"]=serial）只作用于该设备，且覆盖该设备的机型规则
    · 机型规则匹配在线设备（归一化后相等或互相包含），同机型多台设备轮流分配，避免同一账号连发
    · 设备不在本轮运行集合 / 机型无匹配设备 → 跳过并写日志
    """
    models = wait_device_models(serials, timeout=20)
    model_rules, device_rules = {}, {}
    for r in rules:
        sec = int(r.get("second", 0))
        if r.get("device"):
            device_rules.setdefault(r["device"], []).append((sec, r["text"]))
        elif r.get("model"):
            model_rules.setdefault(r["model"], []).append((sec, r["text"]))

    scale = float(cfg("comment_time_scale", SCRIPT_TIME_SCALE))
    picked, missing_devices, missing_models = [], [], []
    covered = set()        # 已有专属规则的设备，不再承接机型规则
    for sn, rs in device_rules.items():
        if sn not in serials:
            missing_devices.append((sn, len(rs)))
            continue
        covered.add(sn)
        idx = serials.index(sn)
        for sec, text in sorted(rs):
            picked.append((int(sec * scale), idx, text))
        log_for("scheduler", f"  设备 {sn}（{models.get(sn) or '机型未知'}）：{len(rs)} 条专属规则")

    for model, rs in model_rules.items():
        matched = [i for i, s in enumerate(serials)
                   if s not in covered and model_matches(model, models.get(s, ""))]
        shadowed = [s for s in serials
                    if s in covered and model_matches(model, models.get(s, ""))]
        if shadowed:
            log_for("scheduler", f"  机型「{model}」：{len(shadowed)} 台设备已设专属规则，"
                                 f"不再执行机型规则（{', '.join(shadowed)}）")
        if not matched:
            if not shadowed:
                missing_models.append((model, len(rs)))
            continue
        rs = sorted(rs)
        for i, (sec, text) in enumerate(rs):
            picked.append((int(sec * scale), matched[i % len(matched)], text))
        log_for("scheduler", f"  机型「{model}」：{len(rs)} 条规则 → "
                             f"{len(matched)} 台设备（{', '.join(serials[i] for i in matched)}）")

    for sn, n in missing_devices:
        log_for("scheduler", f"设备专属规则 {sn} 不在本轮设备中，跳过其 {n} 条规则")
    for model, n in missing_models:
        log_for("scheduler", f"规则机型「{model}」当前没有匹配的在线设备，跳过其 {n} 条规则")

    if not picked:
        return None

    picked.sort(key=lambda x: x[0])
    schedule, prev = [], 0
    for sec, idx, text in picked:
        delay = max(0, sec - prev)
        prev = sec
        schedule.append((delay, idx, text))

    log_for("scheduler", f"已加载评论规则：{len(schedule)} 条 / 覆盖 {fmt_clock(picked[0][0])}–"
                         f"{fmt_clock(picked[-1][0])}（{len(serials) - len(missing_devices)} 台设备参与，"
                         f"时间轴 ×{scale:g}）")
    return schedule


def load_preset_schedule(device_count, path=None):
    """
    读取手动预设文件「评论预设.txt」。
    每行格式：  时间(分:秒)  [@设备号]  台词
      - @设备号 可省略，省略时按 0→1→2… 轮流分配
      - # 开头与空行忽略；时间乱序会自动排序
    手动预设尊重用户指定的设备号，不做角色重绑。
    path 为 None 时使用本轮配置指定的文件（界面校验可显式传入）。
    返回 None 表示无预设（继续尝试 JSON 剧本 / 内置排程）。
    """
    if not comments_enabled():
        return None
    path = path or preset_schedule_path()
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            raw_lines = f.read().splitlines()
    except Exception as e:
        log_for("scheduler", f"预设文件读取失败（{e}），尝试其他排程来源")
        return None

    line_re = re.compile(r"^\s*(\d{1,3})[:：](\d{1,2})\s+(?:@(\d+)\s+)?(.+?)\s*$")
    items, skipped = [], []
    for lineno, raw in enumerate(raw_lines, start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = line_re.match(line)
        if not m:
            skipped.append(f"第{lineno}行格式不对: {line[:30]}")
            continue
        sec = int(m.group(1)) * 60 + int(m.group(2))
        dev = int(m.group(3)) if m.group(3) is not None else None
        text = m.group(4)
        # 台词基础校验：表情 / 波浪号（取消字数上限）
        if EMOJI_RE.search(text) or "~" in text:
            skipped.append(f"第{lineno}行含表情/波浪号，已跳过: {text[:20]}")
            continue
        items.append((sec, dev, text))

    if not items:
        if skipped:
            log_for("scheduler", f"预设文件没有有效评论（{len(skipped)} 行被跳过），尝试其他排程来源")
        return None

    items.sort(key=lambda x: x[0])
    # 未指定设备的评论按顺序轮流分配
    auto_idx = 0
    for i, (sec, dev, text) in enumerate(items):
        if dev is None:
            items[i] = (sec, auto_idx % device_count, text)
            auto_idx += 1

    schedule, prev = [], 0
    for sec, dev, text in items:
        if dev >= device_count:
            log_for("scheduler", f"设备号 @{dev} 超出在线设备数，跳过: {text[:15]}")
            continue
        delay = max(0, sec - prev)
        prev = sec
        schedule.append((delay, dev, text))

    span_min = round(items[-1][0] / 60, 1) if items else 0
    log_for("scheduler", f"已加载评论预设：{len(schedule)} 条 / 覆盖约 {span_min} 分钟（手动预设，设备号按文件指定）")
    if skipped:
        for s in skipped[:10]:
            log_for("scheduler", f"  预设跳过：{s}")
    return schedule


def load_script_schedule(device_count, serials=None):
    """
    读取排程来源，转换成排程三元组 (等待秒数, 设备索引, 文案)。
    优先级：机型评论规则.json → 旧版 评论预设.txt → comment_script.json → 内置排程。
    每次运行都重新打乱「角色↔设备」绑定（仅剧本模式），同一账号不会固定同一性格。
    返回 None 表示无可用剧本（调用方回落到内置排程）。
    """
    serials = list(serials or [f"device{i}" for i in range(device_count)])
    if not serials:
        return None
    # 第一优先级：机型规则 JSON（界面「评论预设」页维护）
    rules = load_comment_rules()
    if rules:
        sched = build_model_rule_schedule(serials, rules)
        if sched:
            return sched
        # 已配置机型规则但没有匹配设备：视为「本轮不发评论」，不回落硬编码排程
        log_for("scheduler", "机型规则未匹配到任何在线设备，本轮不发送评论")
        return []
    # 第二优先级：旧版文本预设（已弃用，仍可读）
    preset = load_preset_schedule(device_count)
    if preset:
        log_for("scheduler", "提示：正在使用旧版 评论预设.txt，建议在界面中改为机型规则")
        return preset
    if not comments_enabled():
        return None
    if not os.path.exists(COMMENT_SCRIPT_FILE):
        log_for("scheduler", f"未找到剧本文件 {os.path.basename(COMMENT_SCRIPT_FILE)}，使用内置排程")
        return None
    try:
        with open(COMMENT_SCRIPT_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        log_for("scheduler", f"剧本文件读取失败（{e}），使用内置排程")
        return None

    entries = [e for e in data.get("entries", []) if str(e.get("text", "")).strip()]
    if not entries:
        log_for("scheduler", "剧本内容为空，使用内置排程")
        return None
    entries.sort(key=lambda e: e.get("abs_t", 0))

    # 角色↔设备重绑：只重排实际用到的槽位，发言节奏不变，但每次跑的账号不同
    used = sorted({int(e.get("dev", 0)) for e in entries})
    shuffle_binding = bool(cfg("comment_shuffle_binding", SHUFFLE_PERSONA_BINDING))
    scale = float(cfg("comment_time_scale", SCRIPT_TIME_SCALE))
    if shuffle_binding and device_count > 1:
        slots = list(range(device_count))
        random.shuffle(slots)
        remap = {old: slots[i % len(slots)] for i, old in enumerate(used)}
    else:
        remap = {old: old for old in used}

    schedule, prev = [], 0
    for e in entries:
        t = int(e.get("abs_t", 0) * scale)
        delay = max(0, t - prev)
        prev = t
        dev = remap.get(int(e.get("dev", 0)), 0)
        if dev >= device_count:
            continue
        schedule.append((delay, dev, str(e["text"]).strip()))

    meta = data.get("meta", {})
    log_for("scheduler", f"已加载 AI 剧本：{len(schedule)} 条 / 约 {meta.get('span_minutes', '?')} 分钟"
                         f"（{'角色已随机重绑' if shuffle_binding else '沿用剧本绑定'}，时间轴 ×{scale:g}）")
    roles = {}
    for e in entries:
        roles.setdefault(int(e.get("dev", 0)), set()).add(e.get("role", ""))
    for old in used:
        r = "、".join(sorted(x for x in roles.get(old, set()) if x))
        log_for("scheduler", f"  设备{remap.get(old)} ← 剧本槽{old}：{r}")
    return schedule


def start_global_scheduler(serials):
    """等待排程起点触发后，按 schedule 依次让指定设备发送不重复评论"""
    if not comments_enabled():
        log_for("scheduler", "评论功能已关闭（comment_enabled=关），本轮不发送任何评论")
        return
    schedule = load_script_schedule(len(serials), serials)
    fallback = [
        (110, 0, "27 届汉语言无四级无实习，秋招投哪些国企好？"),
        (121, 1, "电气专业，民办本科该怎么规划，现在大一。"),
        (60, 2, "26 届择业期，投校招还是社招？"),
        (60, 3, "视传报国企宣传岗，简历抓什么关键词？"),
        (140, 4, "国企企业文化去哪找？"),
        (60, 5, "计算机现在好就业吗？"),
        (40, 7, "现在的设计岗就业行情怎么样？"),
        (113, 6, "专升本，民办本科，计算机，能去什么层级国企？"),
        (111, 8, "用 QQ 邮箱投国企网申行不行？"),
        (111, 9, "投完岗位之后，什么时候开始刷题备考？"),
        (140, 0, "网申石沉大海，连笔试机会都拿不到，一般是什么原因？"),
        (20, 1, "秋招和春招差距到底有多大？"),
        (80, 2, "28届现在需要准备什么？"),
        (89, 8, "央国企笔试一般考什么"),
        (167, 3, "好几家笔试时间撞车，这种情况怎么取舍？"),
        (60, 4, "半结构化面试高频会问哪些问题？"),
        (27, 5, "无领导小组讨论，不抢发言会不会扣分？"),
        (34, 7, "投多个岗位会不会全部失效？"),
        (90, 9, "什么是择业期，还算应届生吗？"),
        (56, 0, "终面重点考察我们什么，怎么提高通过率？"),
        (18, 1, "网申主要看专业还是看生源地？"),
        (111, 2, "无领导小组讨论要抢leader吗？"),
        (120, 3, "网申截止卡点提交可以吗？"),
        (120, 4, "28届学生，现在可以参加秋招吗？"),
        (140, 5, "校招和社招相比，待遇差距有多大？"),
        (60, 6, "27届机械，现在还来得及投央国企吗？"),
        (37, 7, "网申总被刷，到底是什么原因？"),
        (140, 9, "秋招什么时间投递最合适？"),
        (140, 8, "双非本科，进央国企机会大不大？"),
        (140, 0, "大学四年没有实习、没有项目、没有可量化的成果，还有没有救？"),
        (140, 1, "简历该怎么写，有什么格式上的要求"),

    ]

    if schedule is None:
        log_for("scheduler", f"使用内置排程（{len(fallback)} 条硬编码评论）")
        schedule = fallback
    if not schedule:
        log_for("scheduler", "本轮没有可执行的评论规则，排程直接结束")
        return

    log_for("scheduler", "等待排程起点触发以启动全局排程...")
    while not first_comment_event.wait(timeout=0.5):
        if stop_requested():
            log_for("scheduler", "收到停止指令，排程在启动前终止")
            return
    if stop_requested():
        log_for("scheduler", "收到停止指令，排程终止")
        return
    with first_comment_lock:
        start_time = first_comment_time or time.time()
    log_for("scheduler", f"排程起点已触发，全局排程从 {time.strftime('%H:%M:%S', time.localtime(start_time))} 开始按步骤执行")

    elapsed = 0
    for idx, (delay, dev_idx, msg) in enumerate(schedule, start=1):
        elapsed += max(0, delay)
        if stop_requested():
            log_for("scheduler", f"收到停止指令，排程在第 {idx} 步前终止")
            return
        dev_label = serials[dev_idx] if 0 <= dev_idx < len(serials) else f"索引{dev_idx}"
        log_for("scheduler", f"排程第 {idx} 步：{fmt_clock(elapsed)}（等 {delay}s）→ 设备 {dev_label}：{msg}")
        if not sleep_interruptible(delay):
            log_for("scheduler", f"收到停止指令，排程在第 {idx} 步等待中终止")
            return
        if dev_idx < len(serials):
            target_serial = serials[dev_idx]
            d = get_live_device(target_serial)      # 取清理后台后重建的最新连接
            if d:
                if not wait_for_device_recovered(target_serial):
                    log_for(target_serial, f"设备仍在掉线重进中，跳过消息: {msg}")
                    continue
                # 发送前完整审查：即使监测还没发现掉线，也不会在非直播间误发评论
                try:
                    verdict, desc, _ = audit_room_state(d, target_keyword())
                    if verdict == "left":
                        log_for(target_serial, f"发送前审查未通过（{desc}），跳过消息并请求重进: {msg}")
                        signal_reenter(target_serial, "评论排程发送前审查确认已离开直播间")
                        continue
                    if verdict == "unknown":
                        log_for(target_serial, f"发送前审查未能取证，保守跳过该条评论: {msg}")
                        continue
                    log_for(target_serial, f"发送前审查通过：{desc.split(' || ')[0]}")
                except Exception as e:
                    log_for(target_serial, f"发送前审查异常: {e}")
                try:
                    log_for(target_serial, f"排程发送触发: {msg}")
                    send_comment_once_for_device(d, msg)
                except Exception as e:
                    log_for(target_serial, f"排程发送异常: {e}")
            else:
                log_for(target_serial, f"排程时间到，但设备未连接或不可用，跳过消息: {msg}")
        else:
            log_for("scheduler", f"目标设备索引 {dev_idx} 超出已连接设备数 ({len(serials)})，跳过消息: {msg}")

    log_for("scheduler", "全局排程已执行完毕。")


# ============================================================
# 九、主入口
# ============================================================

def main():
    adb = adbutils.AdbClient()
    devices = adb.device_list()
    if not devices:
        print("没有检测到 adb 设备，请用 adb devices 确认连接")
        return

    serials = [dev.serial for dev in devices]
    print("检测到设备：", serials)
    print(f"目标直播间关键词：{target_keyword()}")
    print(f"排程起点延迟：{cfg('comment_start_delay', FIRST_COMMENT_DELAY)} 秒")
    print(f"掉线监测：每 {cfg('audit_interval', LIVE_ROOM_CHECK_INTERVAL)} 秒做一次严格审查；"
          f"连续 {cfg('audit_confirm_count', MISS_CONFIRM_COUNT)} 次异常才确认掉线；"
          f"另有批次前/点赞内即时复查")
    print(f"审查阈值：证据分 ≥ {cfg('audit_score_min', ROOM_SCORE_MIN)}（强制输入框={MONITOR_STRICT_INPUT}，"
          f"activity 证据={MONITOR_USE_ACTIVITY}，审查日志={MONITOR_DEBUG_DETAIL}）")

    scheduler_thread = threading.Thread(target=start_global_scheduler, args=(serials,), daemon=True)
    scheduler_thread.start()

    with ThreadPoolExecutor(max_workers=min(MAX_CONCURRENT_DEVICES, len(serials))) as exe:
        futures = [exe.submit(run_on_device, s) for s in serials]
        try:
            for f in futures:
                f.result()
        except KeyboardInterrupt:
            print("\n用户中断，尝试停止所有设备任务...")
        except Exception as e:
            print("主线程异常:", e)

    if scheduler_thread.is_alive():
        log_for("main", "等待全局排程线程结束...")
        scheduler_thread.join(timeout=5)

    log_for("main", "主程序退出。")


if __name__ == "__main__":
    main()