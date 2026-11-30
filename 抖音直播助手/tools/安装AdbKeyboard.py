# -*- coding: utf-8 -*-
"""
批量给所有在线安卓设备安装 / 启用 AdbKeyboard（com.android.adbkeyboard）
=========================================================================
用途：中文输入兜底通道。安装后由主脚本决定何时切换 IME，本脚本默认
      「只安装 + 启用（enable）」，不改变设备当前默认输入法，避免影响日常使用。

用法：
    python 安装AdbKeyboard.py            # 安装 + 启用，不改默认输入法
    python 安装AdbKeyboard.py --set-default   # 额外把默认输入法切到 AdbKeyboard
    python 安装AdbKeyboard.py --restore       # 把默认输入法切回安装前记录的原输入法

执行结果会落盘到 adbkeyboard_install_result.txt，便于复查。
"""
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ADB = os.environ.get("ADB_PATH") or "adb"      # platform-tools 不在 PATH 时，用环境变量 ADB_PATH 指定
APK = os.path.join(HERE, "..", "assets", "apk", "ADBKeyboard.apk")
PKG = "com.android.adbkeyboard"
IME_ID = "com.android.adbkeyboard/.AdbIME"
ORIG_IME_FILE = os.path.join(HERE, "adbkeyboard_orig_ime.txt")
RESULT_FILE = os.path.join(HERE, "adbkeyboard_install_result.txt")


def adb(serial, *args, timeout=90):
    """执行 adb 命令，返回 (returncode, 输出文本)"""
    cmd = [ADB, "-s", serial] + list(args)
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        out = (p.stdout or b"").decode("utf-8", "ignore")
        err = (p.stderr or b"").decode("utf-8", "ignore")
        return p.returncode, (out + err).strip()
    except subprocess.TimeoutExpired:
        return -1, "TIMEOUT"
    except Exception as e:
        return -1, f"EXC:{e}"


def list_devices():
    p = subprocess.run([ADB, "devices"], capture_output=True, timeout=30)
    out = (p.stdout or b"").decode("utf-8", "ignore")
    serials = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            serials.append(parts[0])
    return serials


def is_installed(serial):
    _, out = adb(serial, "shell", f"pm list packages {PKG}")
    return f"package:{PKG}" in out


def ime_enabled(serial):
    _, out = adb(serial, "shell", "ime", "list", "-s")
    return IME_ID in out.replace("\r", "")


def get_default_ime(serial):
    _, out = adb(serial, "shell", "settings", "get", "secure", "default_input_method")
    return out.replace("\r", "").strip()


def install_one(serial, set_default=False):
    """安装 + 启用；返回结果字典"""
    r = {"serial": serial, "installed_before": None, "action": "", "ok": False, "detail": ""}
    if not os.path.exists(APK):
        r["detail"] = f"APK 不存在: {APK}"
        return r

    before_default = get_default_ime(serial)
    r["orig_ime"] = before_default

    r["installed_before"] = is_installed(serial)
    if r["installed_before"]:
        r["action"] = "已存在，跳过安装"
    else:
        code, out = adb(serial, "install", "-r", "-t", "-g", APK, timeout=180)
        tail = out.splitlines()[-1] if out else ""
        if "Success" in out:
            r["action"] = "安装成功"
        else:
            r["action"] = "安装失败"
            r["detail"] = tail
            return r

    # 启用输入法（enable 不等于设为默认）
    adb(serial, "shell", "ime", "enable", IME_ID)
    time.sleep(0.4)
    if not ime_enabled(serial):
        r["action"] += " / 启用失败"
        r["detail"] = "ime list 中未出现 " + IME_ID
        return r

    if set_default:
        adb(serial, "shell", "ime", "set", IME_ID)
        time.sleep(0.4)
        now = get_default_ime(serial)
        if now == IME_ID:
            r["action"] += " / 已设为默认"
        else:
            r["action"] += f" / 设为默认失败(当前={now})"
            return r

    r["ok"] = True
    return r


def main():
    set_default = "--set-default" in sys.argv
    restore = "--restore" in sys.argv
    serials = list_devices()
    if not serials:
        print("没有在线设备")
        return

    if restore:
        if not os.path.exists(ORIG_IME_FILE):
            print("没有记录原始输入法，无法恢复")
            return
        with open(ORIG_IME_FILE, encoding="utf-8") as f:
            mapping = dict(line.strip().split("\t", 1) for line in f if "\t" in line)
        for s in serials:
            orig = mapping.get(s)
            if not orig:
                print(f"[{s}] 无记录，跳过")
                continue
            adb(s, "shell", "ime", "set", orig)
            adb(s, "shell", "settings", "put", "secure", "default_input_method", orig)
            print(f"[{s}] 已恢复默认输入法 -> {orig}  当前={get_default_ime(s)}")
        return

    print(f"目标 APK: {APK}")
    print(f"在线设备 {len(serials)} 台，开始处理（{'设为默认' if set_default else '仅安装+启用'}）...\n")

    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(lambda s: install_one(s, set_default), serials))

    # 记录原始输入法，方便 --restore
    with open(ORIG_IME_FILE, "w", encoding="utf-8") as f:
        for r in results:
            f.write(f"{r['serial']}\t{r.get('orig_ime', '')}\n")

    ok_count = 0
    lines = []
    print(f"{'设备':<20}{'结果':<12}{'说明'}")
    print("-" * 70)
    for r in results:
        flag = "OK" if r["ok"] else "FAIL"
        if r["ok"]:
            ok_count += 1
        line = f"{r['serial']:<20}{flag:<12}{r['action']} {r['detail']}"
        print(line)
        lines.append(line)

    summary = f"\n成功 {ok_count}/{len(results)} 台；当前默认输入法未改动（可用 --set-default 切换）"
    print(summary)
    lines.append(summary)

    with open(RESULT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
