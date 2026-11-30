# -*- coding: utf-8 -*-
"""
10 台设备中文输入通道实测（只输入，不发送）
=========================================================================
目的：验证「不依赖第三方 AdbKeyboard」时，各设备的中文评论能否可靠写入输入框。

安全边界：
  · 只在抖音【搜索框】里做输入测试，不进入直播间、不点发送、不点赞；
  · 每条通道测试后立刻清空输入框，结束时退出搜索页。

复用主脚本 _try_input_channel / _comment_box_has / _clear_comment_box，
保证测的就是生产代码真正会走的逻辑。

用法： python 输入通道实测.py
输出： 控制台表格 + 输入通道实测结果.json / .txt
"""
import importlib.util
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
MAIN_PY = os.path.join(ROOT, "src", "抖音直播助手-dsh(3).py")
ADB = os.environ.get("ADB_PATH") or "adb"

CHANNELS = [
    ("set_text", "无障碍setText"),
    ("ime_broadcast", "u2内置IME广播"),
    ("focused_set_text", "焦点setText"),
    ("clipboard", "剪贴板粘贴"),
]
PROBES = {
    "set_text": "老师网申要传PDF吗",
    "ime_broadcast": "笔试一般考什么内容",
    "focused_set_text": "现在投还来得及吗",
    "clipboard": "我家孩子也想了解下",
}


def load_main():
    """按文件路径加载主脚本（模块名含中文括号，不能用普通 import）"""
    spec = importlib.util.spec_from_file_location("dsh_main", MAIN_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = load_main()
u2 = M.u2
PACKAGE = M.PACKAGE
log_for = M.log_for


def list_devices():
    p = subprocess.run([ADB, "devices"], capture_output=True, timeout=30)
    out = (p.stdout or b"").decode("utf-8", "ignore")
    return [l.split()[0] for l in out.splitlines()[1:] if len(l.split()) >= 2 and l.split()[1] == "device"]


def open_search_page(d, serial):
    """重启抖音并打开搜索页；失败返回 False"""
    try:
        d.app_start(PACKAGE, stop=True)
        time.sleep(4.0)
    except Exception as e:
        log_for(serial, f"启动抖音异常: {e}")

    # 先回到首页（若上次停在直播间/其他页，退到首页视频流）
    for _ in range(3):
        if d(className="android.widget.EditText").exists(timeout=1.0):
            return True
        try:
            d.press("back")
        except Exception:
            pass
        time.sleep(0.8)

    cands = [
        lambda: d(description="搜索"),
        lambda: d(descriptionContains="搜索"),
        lambda: d(text="搜索"),
    ]
    for fn in cands:
        try:
            el = fn()
            if el.exists(timeout=1.2):
                el.click()
                time.sleep(1.8)
                if d(className="android.widget.EditText").exists(timeout=2.5):
                    return True
        except Exception:
            pass

    # 坐标兜底：顶栏右侧放大镜
    try:
        w, h = d.window_size()
        for xr, yr in ((0.90, 0.065), (0.86, 0.07), (0.93, 0.06)):
            d.click(int(w * xr), int(h * yr))
            time.sleep(1.5)
            if d(className="android.widget.EditText").exists(timeout=2.0):
                return True
    except Exception:
        pass
    return False


def test_device(serial):
    r = {"serial": serial, "opened": False, "channels": {}, "note": ""}
    try:
        d = u2.connect(serial)
        d.serial = serial
    except Exception as e:
        r["note"] = f"连接失败: {e}"
        return r

    if not open_search_page(d, serial):
        r["note"] = "打不开搜索页（已跳过，不影响结论之外的其他通道）"
        return r

    r["opened"] = True
    edt = d(className="android.widget.EditText")
    try:
        edt.click()
        time.sleep(0.3)
    except Exception:
        pass

    for name, label in CHANNELS:
        probe = PROBES[name]
        M._clear_comment_box(d, edt)
        claimed = M._try_input_channel(d, edt, probe, serial, name)
        state = M._comment_box_has(edt, probe)
        got = M._read_comment_box_text(edt)
        ok = bool(claimed and state is True)
        r["channels"][label] = {"ok": ok, "claimed": claimed, "readback": got}
        log_for(serial, f"[{label}] {'通过' if ok else '失败'}  读回={got!r}")
        M._clear_comment_box(d, edt)

    # 收尾：清空并退出搜索页，回到首页
    try:
        M._clear_comment_box(d, edt)
        d.press("back")
        time.sleep(0.6)
        d.press("home")
    except Exception:
        pass
    return r


def main():
    serials = list_devices()
    if not serials:
        print("没有在线设备")
        return
    print(f"在线设备 {len(serials)} 台，开始中文输入通道实测（不会发送任何评论）...\n")

    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(test_device, serials))

    labels = [lb for _, lb in CHANNELS]
    header = f"{'设备':<20}{'搜索页':<8}" + "".join(f"{lb:<16}" for lb in labels)
    print(header)
    print("-" * len(header) * 1)
    for r in results:
        if not r["opened"]:
            print(f"{r['serial']:<20}{'失败':<8}{r['note']}")
            continue
        cells = []
        for lb in labels:
            c = r["channels"].get(lb, {})
            cells.append("通过" if c.get("ok") else "失败")
        print(f"{r['serial']:<20}{'正常':<8}" + "".join(f"{c:<16}" for c in cells))

    # 汇总
    total = sum(1 for r in results if r["opened"])
    print("\n—— 汇总 ——")
    for lb in labels:
        ok_n = sum(1 for r in results if r["opened"] and r["channels"].get(lb, {}).get("ok"))
        print(f"{lb:<16} 成功 {ok_n}/{total}")
    any_ok = sum(1 for r in results if r["opened"] and any(c.get("ok") for c in r["channels"].values()))
    print(f"至少一条通道可用的设备：{any_ok}/{total}")

    with open(os.path.join(BASE, "输入通道实测结果.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print("\n明细已保存：输入通道实测结果.json")


if __name__ == "__main__":
    main()
