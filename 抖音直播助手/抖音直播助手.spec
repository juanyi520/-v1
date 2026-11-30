# -*- mode: python ; coding: utf-8 -*-
# 打包命令（在仓库根目录执行）： pyinstaller 抖音直播助手.spec
import os
from PyInstaller.utils.hooks import collect_all

ROOT = SPECPATH                      # spec 所在目录 = 仓库根目录
SRC = os.path.join(ROOT, "src")

# 核心脚本以「数据文件」方式打入单文件 EXE，界面版运行时会从 _MEIPASS 里按文件名加载
datas = [(os.path.join(SRC, "抖音直播助手-dsh(3).py"), ".")]
binaries = []
hiddenimports = ["runtime_config"]

for pkg in ("uiautomator2", "adbutils", "customtkinter"):
    tmp = collect_all(pkg)
    datas += tmp[0]
    binaries += tmp[1]
    hiddenimports += tmp[2]

a = Analysis(
    [os.path.join(SRC, "抖音直播助手-界面版.py")],
    pathex=[SRC],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="抖音直播助手",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[os.path.join(ROOT, "assets", "icon.ico")],
)
