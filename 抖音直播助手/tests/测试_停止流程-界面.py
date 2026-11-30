"""验证「强制停止」：点一下立刻停止、界面立即释放、线程被杀、设备被强停"""
import importlib.util
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
sys.path.insert(0, SRC)
spec = importlib.util.spec_from_file_location(
    "app_gui", os.path.join(SRC, "抖音直播助手-界面版.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

started = []
adb_calls = []
lock = threading.Lock()


class FakeAdbDevice:
    def __init__(self, serial):
        self.serial = serial

    def shell(self, cmd, timeout=None):
        with lock:
            adb_calls.append((self.serial, cmd))
        return ""


class FakeAdbClient:
    def device(self, serial):
        return FakeAdbDevice(serial)


class StubCore:
    PACKAGE = "com.ss.android.ugc.aweme"
    BASE_DIR = SRC
    MAX_CONCURRENT_DEVICES = 1
    adbutils = type("A", (), {"AdbClient": staticmethod(lambda: FakeAdbClient())})()

    def __init__(self):
        self.STOP_EVENT = threading.Event()
        self.first_comment_event = threading.Event()
        self.first_comment_time = None
        self.connected_lock = threading.Lock()
        self.first_comment_lock = threading.Lock()
        self.connected_devices = {}
        self.device_controls = {}
        self._cfg = None
        self.generation = 0

    def config_locked(self):
        return self._cfg is not None

    def lock_runtime_config(self, snap):
        self._cfg = snap

    def unlock_runtime_config(self):
        self._cfg = None

    def begin_run_generation(self):
        self.generation += 1
        return self.generation

    def start_global_scheduler(self, serials):
        while not self.STOP_EVENT.is_set():
            time.sleep(0.05)

    def run_on_device(self, serial):
        with lock:
            started.append(serial)
        with self.connected_lock:
            self.connected_devices[serial] = object()
            self.device_controls[serial] = {
                "commenting": threading.Event(),
                "pause_like": threading.Event(),
                "need_reenter": threading.Event(),
                "monitor_stop": threading.Event(),
                "monitor_thread": None,
            }
        end = time.time() + 30
        while time.time() < end:      # 模拟设备主循环（应被注入异常杀掉）
            if self.STOP_EVENT.wait(0.05):
                return


mod.messagebox = type("MB", (), {
    "askokcancel": staticmethod(lambda *a, **k: True),
    "showwarning": staticmethod(lambda *a, **k: None),
    "showerror": staticmethod(lambda *a, **k: None),
})()

mod.enable_dpi_awareness()
app = mod.App()
steps = []


def click(widget):
    x = widget.winfo_rootx() + widget.winfo_width() // 2
    y = widget.winfo_rooty() + widget.winfo_height() // 2
    hit = app.winfo_containing(x, y)
    hit.event_generate("<Enter>")
    hit.event_generate("<Button-1>", x=2, y=2, warp=False)
    hit.event_generate("<ButtonRelease-1>", x=2, y=2, warp=False)
    return hit


def p1_start():
    app.core = StubCore()
    app._cfg_note = "test"
    app.selected = {"A": True}
    app._on_start()
    steps.append(("P1 start", app.run_state, app.btn_stop.cget("state")))
    app.after(400, p1_stop)


def p1_stop():
    t0 = time.time()
    click(app.btn_stop)
    app.update()
    cost = (time.time() - t0) * 1000
    steps.append(("P1 instant idle", app.run_state == "idle", round(cost)))
    app.after(700, p1_killed)


def p1_killed():
    steps.append(("P1 thread killed",
                  not (app.worker and app.worker.is_alive()),
                  app.core.STOP_EVENT.is_set(),
                  app.btn_start.cget("state")))
    app.after(300, p2_force_stop_devices)


def p2_force_stop_devices():
    global adb_calls
    adb_calls = []
    app._force_stop_devices(["A", "B"])
    force = [c for c in adb_calls if "force-stop" in c[1]]
    home = [c for c in adb_calls if "keyevent 3" in c[1]]
    steps.append(("P2 devices force-stopped", len(force) == 2, len(home) == 2))
    app.after(200, p3_start)


def p3_start():
    app.selected = {"A": True}
    app._on_start()
    app.update()
    steps.append(("P3 running again", app.run_state))
    app.after(500, p3_esc)


def p3_esc():
    app.btn_stop.event_generate("<Escape>")
    app.update()
    steps.append(("P3 esc stop", app.run_state == "idle"))
    app.after(700, p3_check)


def p3_check():
    steps.append(("P3 esc thread killed", not (app.worker and app.worker.is_alive())))
    for s in steps:
        print("RESULT", s)
    ok = all(s[1] is True for s in steps if isinstance(s[1], bool))
    print("ALL PASS" if ok else "FAILED")
    app.destroy()


app.after(1200, p1_start)
app.mainloop()
