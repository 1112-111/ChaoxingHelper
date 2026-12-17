# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（onedir + 无控制台窗口）。

用法（在项目根目录）：
    python -m pip install pyinstaller
    pyinstaller build.spec --noconfirm

产物：
    dist/ChaoxingHelper/ChaoxingHelper.exe  （整个 dist/ChaoxingHelper 目录一起分发）
    dist/ChaoxingHelper.zip                 （CI 或手动压缩该目录，供 GitHub Release 上传）

说明：
- 打包后用户数据存放在 %APPDATA%\\ChaoxingHelper（config.json / answers.json / screenshots / logs），
  不写入安装目录，升级程序不会丢失配置与题库。
- answers.json 与 config.example.json 作为只读资源随包附带，首次运行自动释放到数据目录。
- 使用 --onedir 而非 --onefile：启动快、被杀毒软件误报的概率更低。
"""
from pathlib import Path

ROOT = Path(SPECPATH)

datas = []
for _name in ("answers.json", "config.example.json"):
    _p = ROOT / _name
    if _p.exists():
        datas.append((str(_p), "."))

_icon = ROOT / "assets" / "icon.ico"
icon = str(_icon) if _icon.exists() else None

hiddenimports = [
    "uiautomation",
    "comtypes",
    "comtypes.stream",
    "pyautogui",
    "pyperclip",
    "PIL",
    "PIL.Image",
    "PIL.ImageGrab",
    "tkinter",
    "tkinter.ttk",
    "tkinter.messagebox",
    "app_paths",
]

a = Analysis(
    ["chaoxing_homework.py"],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["numpy", "matplotlib", "pandas", "scipy", "pytest"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ChaoxingHelper",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # 双击不弹黑色控制台；日志写入 %APPDATA%\ChaoxingHelper\logs
    disable_windowed_traceback=False,
    icon=icon,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="ChaoxingHelper",
)
