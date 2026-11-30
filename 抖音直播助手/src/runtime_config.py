# -*- coding: utf-8 -*-
"""
运行配置模型（启动前配置 · 启动后只读快照）
================================================
职责：
1. 集中声明所有可配置项的「名称 / 类型 / 默认值 / 取值范围 / 校验规则」
2. 把界面或 JSON 里的原始值规范化为强类型字典，校验失败给出逐项错误
3. 生成不可变快照 ConfigSnapshot：属性只读、内部字典为 MappingProxyType
4. 把快照一次性写入核心模块（并锁定），运行期间核心统一通过 cfg() 读取

设计约束：
· 配置只在「开始运行」时读取一次；锁定后任何再次 apply 都会抛异常
· 快照不提供 set / update / __setitem__，界面也无法绕过
· 核心脚本不 import 本模块，只依赖快照的 get()，避免打包耦合
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections import OrderedDict
from types import MappingProxyType

CONFIG_FILENAME = "启动配置.json"
SCHEMA_VERSION = 1


class ConfigError(ValueError):
    """配置校验失败：errors 为 [(字段 key, 错误说明)]"""

    def __init__(self, errors, warnings=None):
        self.errors = list(errors or [])
        self.warnings = list(warnings or [])
        text = "；".join(f"{k}：{m}" for k, m in self.errors) or "配置不合法"
        super().__init__(text)


class Field:
    """单个配置项的元数据与解析规则"""

    KINDS = ("int", "float", "bool", "str", "file")

    def __init__(self, key, label, group, kind, default, *,
                 minimum=None, maximum=None, hint="", choices=None,
                 min_len=1, max_len=200):
        if kind not in self.KINDS:
            raise ValueError(f"未知字段类型: {kind}")
        self.key = key
        self.label = label
        self.group = group
        self.kind = kind
        self.default = default
        self.minimum = minimum
        self.maximum = maximum
        self.hint = hint
        self.choices = choices
        self.min_len = min_len
        self.max_len = max_len

    # ---------- 展示 ----------
    def type_name(self):
        return {"int": "整数", "float": "小数", "bool": "开关",
                "str": "文本", "file": "文件名"}[self.kind]

    def range_text(self):
        if self.kind == "bool":
            return "开 / 关"
        if self.kind in ("int", "float"):
            unit = " 秒" if self.key.endswith(("_interval", "_delay", "_rest")) else ""
            if self.minimum is not None and self.maximum is not None:
                return f"{self.minimum} ~ {self.maximum}{unit}"
            return "不限"
        if self.kind == "file":
            return ".txt 文件名，不含路径"
        return f"{self.min_len} ~ {self.max_len} 字符"

    def default_text(self):
        if self.kind == "bool":
            return "开" if self.default else "关"
        if self.kind == "float":
            return f"{self.default:g}"
        return str(self.default)

    # ---------- 解析 ----------
    def parse(self, value):
        """返回 (规范值, 错误说明或 None)"""
        try:
            if self.kind == "bool":
                return self._parse_bool(value)
            if self.kind == "int":
                return self._parse_int(value)
            if self.kind == "float":
                return self._parse_float(value)
            if self.kind == "file":
                return self._parse_file(value)
            return self._parse_str(value)
        except Exception as e:  # 兜底，绝不让单个脏值打断整体构建
            return None, str(e) or "无法解析"


    @staticmethod
    def _parse_bool(value):
        if isinstance(value, bool):
            return value, None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if value in (0, 1):
                return bool(value), None
            return None, "开关只能是 开 / 关"
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "on", "是", "开", "开启"):
            return True, None
        if text in ("0", "false", "no", "off", "否", "关", "关闭", ""):
            return False, None
        return None, "开关只能是 开 / 关（true/false）"

    def _parse_int(self, value):
        if isinstance(value, bool):
            return None, "需要整数，不能是开关值"
        try:
            num = float(str(value).strip()) if isinstance(value, str) else float(value)
        except (TypeError, ValueError):
            return None, "需要整数"
        if not float(num).is_integer():
            return None, "需要整数（不能带小数）"
        num = int(num)
        if self.minimum is not None and num < self.minimum:
            return None, f"不能小于 {self.minimum}"
        if self.maximum is not None and num > self.maximum:
            return None, f"不能大于 {self.maximum}"
        return num, None

    def _parse_float(self, value):
        if isinstance(value, bool):
            return None, "需要小数，不能是开关值"
        try:
            num = float(str(value).strip()) if isinstance(value, str) else float(value)
        except (TypeError, ValueError):
            return None, "需要数字"
        num = round(num, 3)
        if self.minimum is not None and num < self.minimum - 1e-9:
            return None, f"不能小于 {self.minimum}"
        if self.maximum is not None and num > self.maximum + 1e-9:
            return None, f"不能大于 {self.maximum}"
        return num, None

    def _parse_str(self, value):
        if value is None:
            return None, "不能为空"
        text = str(value).replace("\r", " ").replace("\n", " ").strip()
        if not text:
            return None, "不能为空"
        if len(text) < self.min_len:
            return None, f"至少 {self.min_len} 个字符"
        if len(text) > self.max_len:
            return None, f"最多 {self.max_len} 个字符"
        return text, None

    def _parse_file(self, value):
        text = str(value or "").strip().strip('"').strip("'")
        if not text:
            return None, "不能为空"
        if os.path.basename(text) != text:
            return None, "只填文件名，不要带目录"
        if not text.lower().endswith(".json"):
            return None, "必须是 .json 文件"
        if len(text) > 64:
            return None, "文件名过长"
        return text, None


# ============================================================
# 字段定义（顺序即界面顺序）
# ============================================================
FIELDS = (
    # ---------------- 直播间 ----------------
    Field("target_keyword", "目标直播间关键词", "直播间", "str",
          "示例直播间关键词",
          min_len=2, max_len=40, hint="与直播间标题一致，进房时按此匹配"),
    Field("max_swipe_attempts", "寻找直播间上滑次数", "直播间", "int", 40,
          minimum=5, maximum=200, hint="在直播推荐页最多上滑多少次找目标"),

    # ---------------- 点赞 ----------------
    Field("like_enabled", "进入直播间后点赞", "点赞", "bool", True,
          hint="关闭后只维持在线、审核与评论，不点赞"),
    Field("like_taps_per_batch", "每批点赞次数", "点赞", "int", 180,
          minimum=10, maximum=600, hint="一批点赞的点击总数"),
    Field("like_tap_interval", "单次点击间隔", "点赞", "float", 0.12,
          minimum=0.05, maximum=2.0, hint="两次点击之间的间隔，过小易被判异常"),
    Field("like_jitter_px", "点击坐标抖动", "点赞", "int", 30,
          minimum=0, maximum=150, hint="在屏幕中心附近随机偏移的像素"),
    Field("like_batch_rest", "批次间歇", "点赞", "float", 1.0,
          minimum=0.0, maximum=30.0, hint="一批结束到下一批之间的等待"),
    Field("like_check_every_n", "点赞内审查频率", "点赞", "int", 15,
          minimum=0, maximum=100, hint="每点击多少次做一次房间审查，0 = 关闭"),

    # ---------------- 评论 ----------------
    Field("comment_enabled", "发送预设评论", "评论", "bool", True,
          hint="关闭后不发送任何评论，仅点赞与审核"),
    Field("comment_preset_file", "机型评论规则文件", "评论", "file", "评论规则.json",
          hint="程序目录下的 .json 机型规则，由界面「评论预设」页维护"),
    Field("comment_start_delay", "首条评论启动延迟", "评论", "int", 60,
          minimum=0, maximum=1800, hint="进入直播间满多少秒后启动排程"),
    Field("comment_time_scale", "评论时间轴缩放", "评论", "float", 1.0,
          minimum=0.2, maximum=5.0, hint="1.0 = 按预设原速；0.5 = 压缩一半"),
    Field("comment_shuffle_binding", "随机重绑角色与设备", "评论", "bool", True,
          hint="每轮把剧本角色随机分配到不同设备"),

    # ---------------- 审核与掉线 ----------------
    Field("audit_interval", "直播间审核间隔", "审核与掉线", "int", 60,
          minimum=10, maximum=600, hint="每隔多少秒完整审查一次是否仍在目标直播间"),
    Field("audit_confirm_count", "连续异常确认次数", "审核与掉线", "int", 3,
          minimum=1, maximum=10, hint="连续多少次异常才判定掉线并重进"),
    Field("audit_confirm_delay", "疑似异常复审间隔", "审核与掉线", "float", 3.0,
          minimum=0.5, maximum=30.0, hint="疑似掉线后，隔多久复审一次"),
    Field("audit_score_min", "判定在房最低证据分", "审核与掉线", "int", 6,
          minimum=1, maximum=15, hint="多项证据合计达到该分数才判定在直播间"),
    Field("reenter_max_attempts", "最大连续重进次数", "审核与掉线", "int", 3,
          minimum=0, maximum=10, hint="0 = 不限次数，超过则停止该设备"),

    # ---------------- 运行 ----------------
    Field("max_runtime_minutes", "单设备运行时长", "运行", "int", 0,
          minimum=0, maximum=720, hint="分钟；0 = 不限时"),
    Field("max_concurrent", "最大并发设备数", "运行", "int", 10,
          minimum=1, maximum=20, hint="同时运行的设备上限"),
)

FIELD_MAP = OrderedDict((f.key, f) for f in FIELDS)
GROUPS = tuple(OrderedDict.fromkeys(f.group for f in FIELDS))


def default_values():
    return {f.key: f.default for f in FIELDS}


def normalize(raw=None):
    """
    把任意来源的原始值规范化为强类型字典。
    返回 (values, errors, warnings)；errors 非空表示配置不可用。
    """
    raw = raw or {}
    values, errors, warnings = {}, [], []
    for f in FIELDS:
        value = raw.get(f.key, f.default)
        parsed, err = f.parse(value)
        if err:
            errors.append((f.key, err))
            values[f.key] = f.default
        else:
            values[f.key] = parsed

    if not values.get("like_enabled") and not values.get("comment_enabled"):
        warnings.append("点赞与评论都已关闭，本轮仅做进房与掉线审核")
    if values.get("comment_start_delay", 0) < 10 and values.get("comment_enabled"):
        warnings.append("首条评论启动延迟很短，建议不小于 10 秒，避免进房即发言")
    if values.get("like_tap_interval", 1) < 0.08 and values.get("like_enabled"):
        warnings.append("点击间隔低于 0.08 秒，触发平台风控的概率会明显上升")
    return values, errors, warnings


class ConfigSnapshot:
    """
    只读配置快照。
    · 构造后不可修改：__setattr__ 抛异常，as_dict() 返回 MappingProxyType
    · get(key) 是核心脚本唯一的读取入口
    """

    __slots__ = ("_data", "_fingerprint", "_locked_at", "_source", "_frozen")

    def __init__(self, values, source="界面"):
        object.__setattr__(self, "_data", MappingProxyType(dict(values)))
        object.__setattr__(self, "_source", str(source))
        object.__setattr__(self, "_locked_at", time.time())
        payload = json.dumps(dict(values), ensure_ascii=False, sort_keys=True)
        object.__setattr__(self, "_fingerprint",
                           hashlib.sha1(payload.encode("utf-8")).hexdigest()[:8])
        object.__setattr__(self, "_frozen", True)

    # ---------- 只读接口 ----------
    def get(self, key, default=None):
        return self._data.get(key, default)

    def __getitem__(self, key):
        return self._data[key]

    def __contains__(self, key):
        return key in self._data

    def keys(self):
        return tuple(self._data.keys())

    def as_dict(self):
        return MappingProxyType(dict(self._data))

    def to_json(self):
        return dict(self._data)

    @property
    def fingerprint(self):
        return self._fingerprint

    @property
    def locked_at(self):
        return self._locked_at

    @property
    def source(self):
        return self._source

    def locked_text(self):
        return (f"#{self._fingerprint} · {len(self._data)} 项 · "
                f"{time.strftime('%H:%M:%S', time.localtime(self._locked_at))} 锁定")

    # ---------- 禁止修改 ----------
    def __setattr__(self, key, value):
        raise TypeError("运行配置已锁定，运行期间不可修改")

    def __delattr__(self, key):
        raise TypeError("运行配置已锁定，运行期间不可修改")

    def __setitem__(self, key, value):
        raise TypeError("运行配置已锁定，运行期间不可修改")

    def update(self, *a, **kw):
        raise TypeError("运行配置已锁定，运行期间不可修改")

    def __repr__(self):
        return f"<ConfigSnapshot {self.locked_text()} source={self._source}>"


def build_snapshot(raw=None, source="界面", strict=True):
    """校验并生成快照；strict=True 时校验失败抛 ConfigError"""
    values, errors, warnings = normalize(raw)
    if errors and strict:
        raise ConfigError(errors, warnings)
    snap = ConfigSnapshot(values, source=source)
    snap_warnings = warnings
    return snap, snap_warnings


# ============================================================
# 持久化：启动前可编辑的配置文件
# ============================================================
def config_path(base_dir):
    return os.path.join(str(base_dir), CONFIG_FILENAME)


def load_file(base_dir):
    """
    读取 启动配置.json。
    返回 (raw_values, info)；文件不存在 / 损坏时返回默认值并给出说明。
    """
    path = config_path(base_dir)
    if not os.path.exists(path):
        return default_values(), "未找到配置文件，使用默认值"
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        return default_values(), f"配置文件读取失败（{e}），使用默认值"
    raw = data.get("values") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return default_values(), "配置文件格式不正确，使用默认值"
    merged = default_values()
    for key in FIELD_MAP:
        if key in raw:
            merged[key] = raw[key]
    # 旧版配置里的 txt 预设文件已弃用，迁移到机型规则 JSON
    if isinstance(merged.get("comment_preset_file"), str) and \
            merged["comment_preset_file"].lower().endswith(".txt"):
        merged["comment_preset_file"] = FIELD_MAP["comment_preset_file"].default
    return merged, f"已载入 {CONFIG_FILENAME}"


def save_file(base_dir, values):
    path = config_path(base_dir)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "values": {k: values.get(k, FIELD_MAP[k].default) for k in FIELD_MAP},
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return path


# ============================================================
# 应用到核心模块（一次性；锁定后拒绝再次应用）
# ============================================================
def apply_to_core(core, snapshot):
    """
    把快照写入核心模块的兼容常量并锁定。
    锁定后核心的所有行为都通过 core.cfg(key) 读取快照，不再看这些常量。
    """
    if getattr(core, "config_locked", lambda: False)():
        raise ConfigError([("_", "本轮配置已锁定，不能重复应用")])

    v = snapshot
    core.TARGET_LIVE_KEYWORD = v["target_keyword"]
    core.SEARCH_TEXT = v["target_keyword"]
    core.MAX_SWIPE_ATTEMPTS = v["max_swipe_attempts"]

    core.TAP_COUNT_PER_BATCH = v["like_taps_per_batch"]
    core.BASE_DELAY = v["like_tap_interval"]
    core.JITTER_PX = v["like_jitter_px"]
    core.BATCH_SLEEP = v["like_batch_rest"]
    core.LIKE_CHECK_EVERY_N_TAPS = v["like_check_every_n"]

    core.FIRST_COMMENT_DELAY = v["comment_start_delay"]
    core.SCRIPT_TIME_SCALE = v["comment_time_scale"]
    core.SHUFFLE_PERSONA_BINDING = v["comment_shuffle_binding"]
    try:
        rule_path = os.path.join(
            str(getattr(core, "BASE_DIR", "") or ""), v["comment_preset_file"])
        core.COMMENT_RULE_FILE = rule_path
        # 旧字段保持指向同一文件，避免外部脚本仍按老名字读取
        core.COMMENT_PRESET_FILE = rule_path
    except Exception:
        pass

    core.LIVE_ROOM_CHECK_INTERVAL = v["audit_interval"]
    core.MISS_CONFIRM_COUNT = v["audit_confirm_count"]
    core.MISS_CONFIRM_DELAY = v["audit_confirm_delay"]
    core.ROOM_SCORE_MIN = v["audit_score_min"]
    core.MAX_RECOVER_ATTEMPTS = v["reenter_max_attempts"]

    minutes = v["max_runtime_minutes"]
    core.MAX_RUNTIME = None if minutes <= 0 else minutes * 60
    core.MAX_CONCURRENT_DEVICES = v["max_concurrent"]

    core.lock_runtime_config(snapshot)
    return snapshot
