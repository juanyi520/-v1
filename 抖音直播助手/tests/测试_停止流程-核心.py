"""核心层停止语义测试：不依赖真机，验证停止能中断点赞/进入/恢复流程"""
import importlib.util
import os
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(BASE), "src")
spec = importlib.util.spec_from_file_location(
    "douyin_core_test", os.path.join(SRC, "抖音直播助手-dsh(3).py"))
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)

results = []


class FakeDevice:
    serial = "FAKE-1"

    def __init__(self):
        self.clicks = 0

    def window_size(self):
        return 1080, 1920

    def click(self, x, y):
        self.clicks += 1


# ---- 1. 停止已置位时 run_on_device 不再连接设备 ----
core.STOP_EVENT.set()
called = {"connect": 0}
orig_connect = core.u2.connect


def boom(serial):
    called["connect"] += 1
    raise AssertionError("不应在停止后连接设备")


core.u2.connect = boom
t0 = time.time()
core.run_on_device("FAKE-1")
results.append(("run_on_device skip after stop",
                called["connect"] == 0, round(time.time() - t0, 3)))
core.u2.connect = orig_connect
core.STOP_EVENT.clear()

# ---- 2. 点赞批次内停止：应立刻中断 ----
core.TAP_COUNT_PER_BATCH = 200
core.BASE_DELAY = 0.05
core.JITTER_PX = 0
dev = FakeDevice()
threading.Timer(0.3, core.STOP_EVENT.set).start()
t0 = time.time()
coords = core.tap_center_with_jitter_for_device(dev, "FAKE-1", count=200,
                                                jitter=0, base_delay=0.05)
elapsed = time.time() - t0
results.append(("like batch aborts on stop", elapsed < 1.2, round(elapsed, 3),
                len(coords)))

# ---- 3. 停止后不再发送评论 ----
core.STOP_EVENT.set()
sent = core.send_comment_once_for_device(dev, "测试评论不应发出")
results.append(("comment skipped after stop", sent is False))
core.STOP_EVENT.clear()

# ---- 4. 停止后掉线恢复流程立即放弃 ----
core.STOP_EVENT.set()
t0 = time.time()
ok = core.recover_to_target_live_for_device("FAKE-1")
results.append(("recover aborts on stop", ok is False, round(time.time() - t0, 3)))
core.STOP_EVENT.clear()

# ---- 5. 停止后进入直播间流程立即放弃 ----
core.STOP_EVENT.set()
t0 = time.time()
ok = core.open_search_and_enter_live_for_device(dev)
results.append(("enter live aborts on stop", ok is False, round(time.time() - t0, 3)))
core.STOP_EVENT.clear()

# ---- 6. 回合代次：新一轮开始后，旧回合线程即使 STOP 被清掉也应判定为失效 ----
old_gen = core.begin_run_generation()
core.begin_run_generation()
results.append(("old generation cancelled",
                core.run_cancelled(old_gen) is True,
                core.run_cancelled(core.current_generation()) is False))

for r in results:
    print("CORE", r)
print("CORE ALL PASS" if all(r[1] for r in results) else "CORE FAILED")
