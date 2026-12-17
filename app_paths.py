#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
路径与运行环境适配 —— app_paths.py
====================================
同时支持「源码运行」与「PyInstaller 打包后的 exe 运行」：

- 资源目录 resource_dir()：只读。源码运行时是脚本所在目录；打包后是 PyInstaller
  的解压目录（sys._MEIPASS），用于读取随包附带的 answers.json / config.example.json。
- 数据目录 data_dir()：可写。源码运行时就是脚本所在目录（保持原有使用习惯）；
  打包后默认是 %APPDATA%\\ChaoxingHelper（安装目录可能只读，升级也会被覆盖），
  可用环境变量 CHAOXING_DATA_DIR 覆盖（绿色便携版可指向 exe 同目录下的 data）。
- data_file(name, seed=True)：获取数据目录下的文件；不存在时从资源目录释放一份默认文件。
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

APP_NAME = "ChaoxingHelper"
APP_DISPLAY_NAME = "学习通作业助手"

# 打包后首次运行需要释放到用户数据目录的默认文件
SEED_FILES = ("answers.json",)


def is_frozen() -> bool:
    """是否运行在 PyInstaller 等打包环境中。"""
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    """只读资源目录（打包后为 _MEIPASS；源码运行为脚本目录）。"""
    if is_frozen():
        base = getattr(sys, "_MEIPASS", None)
        if base:
            return Path(base)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def data_dir() -> Path:
    """可写数据目录（源码运行=脚本目录；打包后=%APPDATA%/ChaoxingHelper）。"""
    env = os.environ.get("CHAOXING_DATA_DIR")
    if env:
        return Path(env).expanduser().resolve()
    if not is_frozen():
        return Path(__file__).resolve().parent
    appdata = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
    base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
    return base / APP_NAME


def ensure_dir(path: Path) -> Path:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return path


def data_file(name: str, seed: bool = False) -> Path:
    """数据目录下的文件路径；seed=True 且文件不存在时，从资源目录复制默认文件。"""
    d = ensure_dir(data_dir())
    path = d / name
    if seed and not path.exists():
        src = resource_dir() / name
        try:
            if src.exists() and src.resolve() != path.resolve():
                shutil.copy2(src, path)
        except Exception:
            pass
    return path


def seed_defaults() -> None:
    """首次运行时释放默认数据文件（目前只有示例题库）。"""
    for name in SEED_FILES:
        data_file(name, seed=True)


def log_dir() -> Path:
    return ensure_dir(data_dir() / "logs")


def setup_stdio(prefix: str = "app") -> Path | None:
    """打包为无控制台窗口（--windowed）时 sys.stdout/stderr 为 None，
    这里重定向到日志文件，避免 print() 崩溃并保留排错日志。
    返回日志文件路径（仅当发生重定向时）。"""
    if sys.stdout is not None and sys.stderr is not None:
        return None
    try:
        path = log_dir() / ("%s_%s.log" % (prefix, time.strftime("%Y%m%d")))
        f = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
        if sys.stdout is None:
            sys.stdout = f
        if sys.stderr is None:
            sys.stderr = f
        return path
    except Exception:
        # 极端情况下退回空设备，至少保证 print 不崩
        try:
            devnull = open(os.devnull, "w", encoding="utf-8")
            if sys.stdout is None:
                sys.stdout = devnull
            if sys.stderr is None:
                sys.stderr = devnull
        except Exception:
            pass
        return None
