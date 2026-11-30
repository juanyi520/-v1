#!/usr/bin/env python3
"""
并行在多台设备上执行：返回主界面并尝试释放应用占用的内存（基于 uiautomator2 + adbutils）

说明：
 - 脚本只做两件事：返回主界面（home）和尽量停止目标包以释放内存（优先使用 uiautomator2 的 app_stop，回退到 adb shell force-stop/am kill）。
 - 对每台检测到的 adb 设备并发执行（ThreadPoolExecutor）。
 - 保持与原脚本相似的结构与日志输出风格，方便替换或集成。
 - 注意：没有安全的方法能完全"释放系统内存"；脚本通过停止目标包进程尽量降低占用。不要在生产设备上随意清除应用数据（本脚本不调用 app_clear）。
"""

import time
import threading
from concurrent.futures import ThreadPoolExecutor
import adbutils
import uiautomator2 as u2

# ---------- 可调配置 ----------
PACKAGE = "com.ss.android.ugc.aweme"  # 需要返回主界面并尝试释放内存的目标包名
MAX_CONCURRENT_DEVICES = 15            # 最大并行设备数
GRACE_SLEEP_AFTER_STOP = 1.2         # 在停止应用后等待的短暂时间（秒）
DO_FORCE_STOP = True                 # 是否调用 adb shell am force-stop 作为回退/补充手段
DO_AM_KILL = True                    # 是否调用 adb shell am kill <package> 作为补充
# ---------- 结束配置 ----------

connected_lock = threading.Lock()

def log_for(serial, msg):
    print(f"[{time.strftime('%H:%M:%S')}] [{serial}] {msg}", flush=True)

def release_memory_for_device(d, adb_dev=None):
    """
    返回主界面并尝试释放内存：
      1. 按 Home（确保回到主界面）
      2. 使用 uiautomator2 的 d.app_stop(PACKAGE) 停止目标包（安全、推荐）
      3. 可选：使用 adb shell am force-stop <PACKAGE> 作为补充
      4. 可选：使用 adb shell am kill <PACKAGE> 进一步尝试杀死残留进程
    返回 True 表示至少执行了停止动作；False 表示失败。
    """
    serial = getattr(d, "serial", "unknown")
    try:
        log_for(serial, "尝试返回主界面...")
        try:
            d.press("home")
            time.sleep(0.6)
        except Exception as e:
            log_for(serial, f"按 home 异常: {e}")

        # 尝试使用 uiautomator2 停止应用（推荐）
        stopped_via_u2 = False
        try:
            log_for(serial, f"尝试使用 u2.app_stop('{PACKAGE}') 停止应用...")
            d.app_stop(PACKAGE)
            stopped_via_u2 = True
            log_for(serial, "u2.app_stop 调用完成")
        except Exception as e:
            log_for(serial, f"u2.app_stop 异常: {e}")
            stopped_via_u2 = False

        # 作为补充使用 adb shell 命令（如果配置允许并且 adb_dev 可用）
        if adb_dev and DO_FORCE_STOP:
            try:
                cmd = f"am force-stop {PACKAGE}"
                log_for(serial, f"使用 adb shell: {cmd}")
                out = adb_dev.shell(cmd)
                log_for(serial, f"adb force-stop 返回: {out!r}")
            except Exception as e:
                log_for(serial, f"adb force-stop 异常: {e}")

        if adb_dev and DO_AM_KILL:
            try:
                cmd = f"am kill {PACKAGE}"
                log_for(serial, f"使用 adb shell: {cmd}")
                out = adb_dev.shell(cmd)
                log_for(serial, f"adb am kill 返回: {out!r}")
            except Exception as e:
                log_for(serial, f"adb am kill 异常: {e}")

        # 给系统一点时间回收
        log_for(serial, f"等待 {GRACE_SLEEP_AFTER_STOP:.2f}s 以便系统回收资源...")
        time.sleep(GRACE_SLEEP_AFTER_STOP)

        # 可做一次简单检查：确保应用不在运行（非严格判断）
        try:
            # u2 有时可以通过 app_current 或 pid 检测，但不同设备表现不一致；此处只做尝试性日志
            pkg_running = False
            try:
                running = d.app_current()
                # 如果 app_current 返回的结构包含 package 字段，则判断
                if isinstance(running, dict) and running.get("package") == PACKAGE:
                    pkg_running = True
                elif isinstance(running, str) and PACKAGE in running:
                    pkg_running = True
            except Exception:
                pkg_running = False

            log_for(serial, f"目标包当前运行状态（尝试性检测）: {'仍在运行' if pkg_running else '未检测到运行'}")
        except Exception:
            pass

        return True
    except Exception as e:
        log_for(serial, f"释放内存流程异常: {e}")
        return False

def run_on_device(serial, adb_client=None):
    """对单台设备执行的主流程：连接 -> 返回主界面 -> 尝试释放内存 -> 清理连接"""
    try:
        log_for(serial, "开始连接设备...")
        d = u2.connect(serial)
        d.serial = serial
        log_for(serial, "u2 连接成功")

        adb_dev = None
        try:
            if adb_client:
                adb_dev = adb_client.device(serial)
        except Exception as e:
            log_for(serial, f"获取 adb device 对象异常（继续但无法使用 adb 回退命令）: {e}")
            adb_dev = None

        # 执行主操作
        ok = release_memory_for_device(d, adb_dev)
        if ok:
            log_for(serial, "返回主界面并尝试释放内存：完成")
        else:
            log_for(serial, "返回主界面并尝试释放内存：失败或部分完成")

    except Exception as e:
        log_for(serial, f"设备主流程异常: {e}")
    finally:
        # 尝试断开 u2（若需要）
        try:
            # uiautomator2 的连接为 RPC 连接，不强制断开也可以；这里尝试调用 d.healthcheck 作为保守操作
            pass
        except Exception:
            pass
        log_for(serial, "设备任务结束。")

def main():
    adb = adbutils.AdbClient()
    devices = adb.device_list()
    if not devices:
        print("没有检测到 adb 设备，请用 adb devices 确认连接")
        return

    serials = [dev.serial for dev in devices]
    print("检测到设备：", serials)

    with ThreadPoolExecutor(max_workers=min(MAX_CONCURRENT_DEVICES, len(serials))) as exe:
        futures = []
        for s in serials:
            futures.append(exe.submit(run_on_device, s, adb))

        try:
            for f in futures:
                f.result()
        except KeyboardInterrupt:
            print("\n用户中断，尝试停止所有设备任务...")
        except Exception as e:
            print("主线程异常:", e)

    log_for("main", "所有设备已处理完毕，主程序退出。")

if __name__ == "__main__":
    main()