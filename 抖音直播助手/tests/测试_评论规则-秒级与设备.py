# -*- coding: utf-8 -*-
"""
评论规则 · 端到端自检（秒级时间 + 机型/设备双视图）
1) 界面渲染：机型行、设备行、关联设备 chips、时间轴
2) 编辑：秒级输入、非法秒/分拦截、设备专属规则、用机型规则填充
3) 保存 / 重载：schema v2（second），兼容旧 minute
4) 核心排程：设备专属优先、同机型多台轮流、无匹配不回落
"""
import os
import sys
import json
import shutil
import tempfile
import importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
sys.path.insert(0, SRC)

spec = importlib.util.spec_from_file_location(
    "ui", os.path.join(SRC, "抖音直播助手-界面版.py"))
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)

ui.enable_dpi_awareness()
ui.App._load_core_async = lambda self: None
ui.App._refresh_devices = lambda self, user=False: None
ui.messagebox.askokcancel = lambda *a, **k: True
ui.messagebox.showwarning = lambda *a, **k: None
ui.messagebox.showerror = lambda *a, **k: None

app = ui.App()
for _ in range(6):
    app.update()

fail = []


def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name + (f"  ({extra})" if extra else ""))
    if not cond:
        fail.append(name)


def row_vals(i):
    _row, mv, sv, tv, _err, _cnt = app.cmt_rows[i]
    return mv.get(), sv.get(), tv.get()


# ---------- 0. 时间格式 ----------
check("界面 90s → 01:30", ui._fmt_clock(90) == "01:30", ui._fmt_clock(90))
check("界面 3725s → 62:05", ui._fmt_clock(3725) == "62:05", ui._fmt_clock(3725))

app.core = ui.load_core(app._preset_path())
check("核心 fmt_clock", app.core.fmt_clock(125) == "02:05", app.core.fmt_clock(125))

# ---------- 1. 机型视图渲染 ----------
app.device_models = {"SN-A": "Redmi K40", "SN-C": "Redmi K40", "SN-B": "HUAWEI P30"}
app.all_serials = list(app.device_models)
app.cmt_devices = dict(app.device_models)
app.cmt_rules = {
    "Redmi K40": [{"m": "1", "s": "30", "text": "老师讲得很细"}],
    "HUAWEI P30": [{"m": "4", "s": "20", "text": "国企网申看什么"}],
}
app.cmt_order = ["Redmi K40", "HUAWEI P30"]
app.cmt_dev_rules = {}
app.cmt_mode = "model"
app.cmt_model = "Redmi K40"
app.cmt_serial = ""
app._cmt_render_sidebar()
app._cmt_render_rules()
app._cmt_render_chips()
app._cmt_draw_timeline()
app.update()

check("机型视图行数", len(app.cmt_rows) == 1, str(len(app.cmt_rows)))
check("秒级回显 1 分 30 秒", row_vals(0) == ("1", "30", "老师讲得很细"), str(row_vals(0)))
chips = [w for w in app.cmt_chips.winfo_children() if isinstance(w, ui.ctk.CTkButton)]
check("关联设备 chips 数量", len(chips) == 2, str([c.cget("text") for c in chips]))
check("时间轴有点", len(app.cmt_timeline.find_all()) > 4)

# ---------- 2. 设备视图 ----------
app._cmt_set_mode("device")
app.update()
check("切到设备视图", app.cmt_mode == "device", app.cmt_mode)
check("默认选中首台设备", app.cmt_serial == "SN-A", app.cmt_serial)
check("设备无专属规则时为空", len(app.cmt_rows) == 0)

app._cmt_add_rule()
app.update()
check("设备视图可新增规则", len(app.cmt_rows) == 1)
check("新规则时间从 0 开始", row_vals(0)[:2] == ("0", "00"), str(row_vals(0)))

mv, sv = app.cmt_rows[0][1], app.cmt_rows[0][2]
mv.set("2")
sv.set("05")
app.cmt_rows[0][3].set("这台设备专属的话术")
app.update()

# 非法秒
sv.set("60")
app.update()
check("秒 60 被拦截", app._cmt_validate(silent=True) is False)
sv.set("05")
app.update()
check("秒 05 通过", app._cmt_validate(silent=True) is True)

# 非法分
mv.set("721")
app.update()
check("分 721 被拦截", app._cmt_validate(silent=True) is False)
mv.set("2")
app.update()

# 表情拦截
app.cmt_rows[0][3].set("带表情😀的文案")
app.update()
check("表情仍被拦截", app._cmt_validate(silent=True) is False)
app.cmt_rows[0][3].set("这台设备专属的话术")
app.update()

app._cmt_stash_rows()
check("设备专属规则入内存",
      app.cmt_dev_rules["SN-A"][0] == {"m": "2", "s": "05", "text": "这台设备专属的话术"},
      str(app.cmt_dev_rules.get("SN-A")))

# 用机型规则填充（覆盖）
app._cmt_fill_from_model()
app.update()
check("用机型规则填充", len(app.cmt_dev_rules["SN-A"]) == 1
      and app.cmt_dev_rules["SN-A"][0]["s"] == "30",
      str(app.cmt_dev_rules.get("SN-A")))

# 恢复成 2:05，便于后续排程断言
app.cmt_dev_rules["SN-A"] = [{"m": "2", "s": "05", "text": "这台设备专属的话术"}]
app._cmt_render_rules()
app.update()
check("设备视图回显专属规则", row_vals(0) == ("2", "05", "这台设备专属的话术"), str(row_vals(0)))

# ---------- 3. 保存 ----------
check("保存成功", app._cmt_save(silent=True) is True)
path = app._preset_path()
data = json.load(open(path, encoding="utf-8"))
check("schema_version = 2", data.get("schema_version") == 2, str(data.get("schema_version")))
check("机型清单持久化", data.get("models") == ["Redmi K40", "HUAWEI P30"], str(data.get("models")))
check("设备映射持久化", data.get("devices", {}).get("SN-A") == "Redmi K40", str(data.get("devices")))
rules = data.get("rules", [])
dev_rules = [r for r in rules if r.get("device")]
model_rules = [r for r in rules if r.get("model") and not r.get("device")]
check("设备专属规则落盘", len(dev_rules) == 1 and dev_rules[0]["second"] == 125, str(dev_rules))
check("机型规则落盘", len(model_rules) == 2, str(model_rules))
check("规则统一用 second", all("second" in r and "minute" not in r for r in rules), "ok")

# ---------- 4. 重新载入 ----------
app.cmt_rules, app.cmt_order, app.cmt_dev_rules = {}, [], {}
app.cmt_devices, app.cmt_mode, app.cmt_serial = {}, "model", ""
app._cmt_load()
app.update()
check("重载机型数", app.cmt_order == ["Redmi K40", "HUAWEI P30"], str(app.cmt_order))
check("重载设备专属", len(app.cmt_dev_rules.get("SN-A", [])) == 1, str(app.cmt_dev_rules))
check("重载秒级时间", app.cmt_rules["Redmi K40"][0]["s"] == "30"
      and app.cmt_rules["Redmi K40"][0]["m"] == "1", str(app.cmt_rules["Redmi K40"]))
check("规则总数", app._cmt_rule_count() == 3, str(app._cmt_rule_count()))

# ---------- 5. 核心排程：设备专属优先 ----------
core = app.core
core.set_device_models({"SN-A": "Redmi K40", "SN-C": "Redmi K40"})
loaded = core.load_comment_rules(path, respect_enabled=False)
check("核心读到 3 条", len(loaded) == 3, str(len(loaded)))
sched = core.build_model_rule_schedule(["SN-A", "SN-C"], loaded)
check("排程生成", bool(sched) and len(sched) == 2, str(sched))
if sched:
    first_dev = sched[0]
    check("机型规则分给未被覆盖的设备", first_dev[0] == 90 and first_dev[1] == 1
          and first_dev[2] == "老师讲得很细", str(first_dev))
    second = sched[1]
    check("设备专属规则只给本机", second[1] == 0 and second[2] == "这台设备专属的话术"
          and second[0] == 35, str(second))

# ---------- 6. 兼容旧 minute 字段 ----------
legacy = os.path.join(HERE, "_旧格式规则.json")
with open(legacy, "w", encoding="utf-8") as f:
    json.dump({"schema_version": 1, "models": ["Redmi K40"],
               "rules": [{"model": "Redmi K40", "minute": 3, "text": "旧格式三分钟"}]},
              f, ensure_ascii=False)
old = core.load_comment_rules(legacy, respect_enabled=False)
check("旧 minute 换算成秒", len(old) == 1 and old[0]["second"] == 180, str(old))
core.set_device_models({"SN-A": "Redmi K40"})
old_sched = core.build_model_rule_schedule(["SN-A"], old)
check("旧格式仍能排程", bool(old_sched) and old_sched[0][0] == 180, str(old_sched))
os.remove(legacy)

# ---------- 7. 旧 txt 迁移保留秒 ----------
tmp = tempfile.mkdtemp(prefix="cmt_")
with open(os.path.join(tmp, ui.PRESET_FILENAME), "w", encoding="utf-8") as f:
    f.write("0:20 @0 你好\n1:45 @1 第二句\n")
old_app_dir = ui.APP_DIR
ui.APP_DIR = tmp
try:
    mig_rules, mig_order, _note = app._cmt_migrate_txt()
finally:
    ui.APP_DIR = old_app_dir
    shutil.rmtree(tmp, ignore_errors=True)
check("txt 迁移分组", mig_order == ["设备0", "设备1"], str(mig_order))
ok_secs = (mig_rules.get("设备0", [{}])[0].get("s") == "20"
           and mig_rules.get("设备1", [{}])[0].get("s") == "45"
           and mig_rules.get("设备1", [{}])[0].get("m") == "1")
check("txt 迁移保留秒精度", ok_secs, str(mig_rules))

# ---------- 8. 无匹配设备不回落 ----------
core.set_device_models({"SN-Z": "iPhone 15"})
res = core.load_script_schedule(1, ["SN-Z"])
check("无匹配机型时不回落", res == [], str(res))

app.destroy()
print("\nRESULT", "ALL PASS" if not fail else f"{len(fail)} FAILED: {fail}")
