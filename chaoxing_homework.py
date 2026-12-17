#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
学习通（超星 Chaoxing）作业自动填写助手 —— chaoxing_homework.py
================================================================
版本: 2.4.1
创建时间: 2026-12-17（v1.0.0）；2026-12-17（v2.0.0 接入智能搜题）；2026-12-17（v2.3.0 悬浮控制窗 + 跳过已完成作业；v2.3.1 修复悬浮窗子线程 CoInitialize；v2.4.0 关闭缓存 + 新题自动纳入题库 + 全题型题库优先；v2.4.1 适配 PyInstaller 打包：数据目录/只读资源分离、无控制台日志重定向、双击 exe 直接进入 run）

核心能力
--------
1. 自动检测 Edge 窗口中打开的学习通页面（作业列表 / 作业作答 页）。
2. 自动读取每道题的题干（优先“全选复制”页面文本，失败时用 Windows 自带 OCR 识别题干截图）。
3. 题库优先：用题干和 answers.json 做相似度匹配，题目顺序变了也能命中。
4. 智能搜题：题库没有的新题，自动通过“网页搜索 + 大模型（DeepSeek / 通义千问 /
   硅基流动 / Kimi / 智谱 / OpenAI / Ollama 等）”生成参考答案，并缓存到
   solved_cache.json；没配大模型 Key 时退化为网页搜索摘要。
5. 自动定位每道题的富文本编辑器（UEditor iframe），用 Windows SendInput
   Unicode 逐字符键入答案（绕过学习通编辑器“只能录入不能粘贴”的限制）。
6. 可选点击「暂时保存」（**绝不会点击「提交」按钮**），并可从作业列表自动遍历未交作业。
7. v2.3.0：run 模式在浏览器界面上方显示置顶悬浮窗（进度 + 暂停 / 开始·继续 / 停止），
   每份作业完成后自动刷新列表状态，已“待批阅/已完成”的作业不会再次进入。
8. v2.4.0：关闭旧缓存 solved_cache.json；题库优先覆盖全部题型（单选/多选/判断/填空/简答），
   题库未命中才调用智能体；智能体答出的新题会自动追加进 answers.json，下次直接命中题库、不再耗 token。

依赖: uiautomation / pyautogui / Pillow（智能搜题只用 Python 标准库；悬浮窗用标准库 tkinter）
配套: smart_solver.py、control_panel.py、app_paths.py、answers.json、config.example.json
用法: python chaoxing_homework.py -h
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from ctypes import wintypes
from pathlib import Path

import app_paths

try:
    import uiautomation as auto
    import pyautogui
except ImportError as exc:  # pragma: no cover
    print("[错误] 缺少依赖: %s" % exc)
    print("请先执行: python -m pip install -r requirements.txt")
    sys.exit(1)

try:
    from control_panel import ControlPanel, TaskControl, TaskStopped
except Exception as _panel_exc:  # tkinter 不可用时退化为无悬浮窗运行
    ControlPanel = None
    TaskControl = None

    class TaskStopped(Exception):  # type: ignore
        pass

    _PANEL_IMPORT_ERROR = _panel_exc
else:
    _PANEL_IMPORT_ERROR = None

from smart_solver import (
    AnswerCache,
    DEFAULT_CACHE_PATH,
    DEFAULT_CONFIG_PATH,
    PRESETS,
    SmartSolver,
    SolverError,
    clean_ocr_stem,
    clean_question_text,
    detect_llm_candidates,
    load_config,
    match_bank,
    normalize_text,
    parse_questions_from_text,
    save_config,
)
from smart_solver import _qtype_kind as question_kind

# --------------------------------------------------------------------------
# 常量与全局配置
# --------------------------------------------------------------------------
VERSION = "2.4.1"
# 路径适配（源码运行=脚本目录；PyInstaller 打包后数据写入 %APPDATA%/ChaoxingHelper，
# 只读资源从打包目录 _MEIPASS 读取，见 app_paths.py）
app_paths.seed_defaults()
BASE_DIR = app_paths.data_dir()
DEFAULT_BANK = app_paths.data_file("answers.json", seed=True)
SCREENSHOT_DIR = BASE_DIR / "screenshots"

DOC_LIST = "作业列表"      # 学习通作业列表页的 Document 名称
DOC_WORK = "作业作答"      # 学习通作业作答页的 Document 名称

auto.SetGlobalSearchTimeout(3)
pyautogui.PAUSE = 0.08
pyautogui.FAILSAFE = True   # 鼠标甩到屏幕左上角可紧急停止脚本

user32 = ctypes.windll.user32

# 悬浮控制窗控制器：仅 run 模式启用，其余子命令为 None
_CONTROL = None


def log(msg: str) -> None:
    print("[助手] " + msg, flush=True)


# ---------- 与悬浮控制窗交互的小工具（无悬浮窗时全部为空操作） ----------
def checkpoint() -> None:
    """暂停/停止检查点：已暂停则等待，已停止则抛 TaskStopped。"""
    ctrl = _CONTROL
    if ctrl is not None:
        ctrl.check()


def ui_headline(text: str) -> None:
    ctrl = _CONTROL
    if ctrl is not None:
        ctrl.set_headline(text)


def ui_step(text: str) -> None:
    ctrl = _CONTROL
    if ctrl is not None:
        ctrl.set_step(text)


def ui_progress(done: int, total: int) -> None:
    ctrl = _CONTROL
    if ctrl is not None:
        ctrl.set_progress(done, total)


def _ui_finish(ok: bool, headline: str, detail: str = "", level: str = "") -> None:
    ctrl = _CONTROL
    if ctrl is not None:
        ctrl.finish(ok, headline, detail, level=level)


# --------------------------------------------------------------------------
# Windows SendInput：任意 Unicode 字符“键盘输入”（不经过剪贴板，不触发 paste 事件）
# --------------------------------------------------------------------------
ULONG_PTR = ctypes.c_size_t


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
INPUT_KEYBOARD = 1
VK_RETURN = 0x0D
SCAN_RETURN = 0x1C


def _send_key(scan: int | None, vk: int = 0, keyup: bool = False) -> None:
    flags = KEYEVENTF_KEYUP if keyup else 0
    if scan is not None:
        flags |= KEYEVENTF_UNICODE
    else:
        scan = SCAN_RETURN
    inp = _INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=_KEYBDINPUT(vk, scan, flags, 0, 0)))
    if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) != 1:
        raise OSError("SendInput 调用失败, GetLastError=%d" % ctypes.GetLastError())


def type_unicode(text: str, delay: float = 0.004) -> None:
    """逐字符以 Unicode 方式键入文本；'\n' 用回车键模拟换行（UEditor 中生成新段落）。"""
    for ch in text:
        checkpoint()
        if ch == "\n":
            _send_key(None, VK_RETURN, False)
            _send_key(None, VK_RETURN, True)
        elif ch == "\r":
            continue
        else:
            _send_key(ord(ch), 0, False)
            _send_key(ord(ch), 0, True)
        if delay:
            time.sleep(delay)


# --------------------------------------------------------------------------
# 窗口 / 页面 / 控件探测
# --------------------------------------------------------------------------
def iter_controls(root, max_depth: int = 80):
    """深度优先遍历 UIA 控件树，逐项产出 (control, depth)。"""
    stack = [(root, 0)]
    while stack:
        ctrl, depth = stack.pop()
        if depth >= max_depth:
            continue
        try:
            kids = ctrl.GetChildren()
        except Exception:
            continue
        for ch in kids:
            yield ch, depth + 1
            stack.append((ch, depth + 1))


def find_edge_window():
    """在所有顶层窗口中寻找 Microsoft Edge 窗口；优先返回加载了学习通页面的那个。"""
    root = auto.GetRootControl()
    candidates = []
    try:
        for c in root.GetChildren():
            if c.ControlTypeName != "WindowControl":
                continue
            nm = c.Name or ""
            if "Edge" in nm or "Chrome" in nm:
                candidates.append(c)
    except Exception:
        pass
    if not candidates:
        return None
    for w in candidates:
        try:
            names = [d.Name or "" for d in visible_docs(w)]
            if any(n in (DOC_LIST, DOC_WORK) for n in names) or "学习通" in (w.Name or ""):
                return w
        except Exception:
            continue
    return candidates[0]


def visible_docs(win, max_depth: int = 18):
    """返回窗口中可见的 DocumentControl（含 iframe 文档），过滤掉宽高为 0 的隐藏标签页。"""
    docs = []
    for ch, _ in iter_controls(win, max_depth):
        try:
            if ch.ControlTypeName == "DocumentControl":
                r = ch.BoundingRectangle
                if r.width() > 50 and r.height() > 50:
                    docs.append(ch)
        except Exception:
            continue
    return docs


def get_state(win):
    """返回 (state, {文档名: DocumentControl})，state ∈ {'work','list','other'}。"""
    named = {}
    for d in visible_docs(win):
        try:
            nm = (d.Name or "").strip()
            if nm:
                named[nm] = d
        except Exception:
            pass
    if DOC_WORK in named:
        return "work", named
    if DOC_LIST in named:
        return "list", named
    return "other", named


def focus_edge(win) -> None:
    """把 Edge 窗口恢复并置前，保证鼠标点击落在浏览器上。"""
    try:
        hwnd = win.NativeWindowHandle
        if hwnd and user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        if hwnd:
            user32.SetForegroundWindow(hwnd)
        time.sleep(0.35)
    except Exception:
        pass


def wait_for_state(want: str, timeout: float = 15.0):
    """轮询直到页面进入 want 状态，返回 (win, docs, state)；超时返回 (win, docs, state)。"""
    deadline = time.time() + timeout
    win = find_edge_window()
    state, docs = ("other", {})
    while time.time() < deadline:
        checkpoint()
        win = find_edge_window()
        if win is not None:
            state, docs = get_state(win)
            if state == want:
                return win, docs, state
        time.sleep(0.4)
    if win is not None:
        state, docs = get_state(win)
    else:
        docs = {}
    return win, docs, state


def screen_click(x: int, y: int, pause: float = 0.4) -> None:
    """点击屏幕坐标 (x, y)。若该位置被悬浮窗遮挡，先临时隐藏小窗再点击。"""
    checkpoint()
    ctrl = _CONTROL
    panel = getattr(ctrl, "panel", None) if ctrl is not None else None
    hidden = False
    try:
        if panel is not None and panel.contains(int(x), int(y)):
            panel.hide_temporarily()
            hidden = True
        pyautogui.click(x, y)
    finally:
        if hidden:
            try:
                panel.restore_after_click()
            except Exception:
                pass
    if pause:
        time.sleep(pause)


def click_rect_center(rect, pause: float = 0.4) -> None:
    x = rect.left + rect.width() // 2
    y = rect.top + rect.height() // 2
    screen_click(x, y, pause=pause)


def click_xy(x: int, y: int, pause: float = 0.4) -> None:
    screen_click(x, y, pause=pause)


# --------------------------------------------------------------------------
# 作业列表页
# --------------------------------------------------------------------------
def row_title(name: str) -> str:
    """作业行名称（形如 '7.电机 ; 已完成'）→ 去掉状态后的作业标题 '7.电机'。"""
    return (name or "").split(" ; ")[0].strip()


def row_status(name: str) -> str:
    """作业行名称 → 状态文本（如 '未交' / '待批阅' / '已完成'），没有分隔符时返回空串。"""
    parts = (name or "").split(" ; ")
    return parts[-1].strip() if len(parts) > 1 else ""


_NON_PENDING_KEYWORDS = ("待批阅", "已完成", "已提交", "已批阅", "已交", "已截止", "已过期", "已结束")


def is_pending_name(name: str) -> bool:
    """只有状态明确是“未交”的作业才算待做；待批阅/已完成等一律跳过。"""
    status = row_status(name) or (name or "")
    if any(k in status for k in _NON_PENDING_KEYWORDS):
        return False
    return "未交" in status


def title_key(name: str) -> str:
    """用于判断“是否同一份作业”的归一化标题（本次运行内去重用）。"""
    return re.sub(r"\s+", "", row_title(name))


def list_rows(list_doc):
    """作业列表中每一行对应的超链接（形如 '7.电机 ; 已完成'）。"""
    rows = []
    for ch, _ in iter_controls(list_doc, 80):
        try:
            if ch.ControlTypeName == "HyperlinkControl" and " ; " in (ch.Name or ""):
                r = ch.BoundingRectangle
                if r.width() > 100 and r.height() > 20:
                    name = ch.Name.strip()
                    rows.append({"name": name,
                                 "title": row_title(name),
                                 "status": row_status(name),
                                 "rect": (r.left, r.top, r.width(), r.height())})
        except Exception:
            continue
    return rows


def list_pending(list_doc, processed=None):
    """作业列表中状态为“未交”的作业行（排除本次运行已处理过的作业标题）。"""
    processed = processed or set()
    out = []
    for r in list_rows(list_doc):
        if not is_pending_name(r["name"]):
            continue
        if title_key(r["name"]) in processed:
            continue
        out.append(r)
    return out


def refresh_list_page(timeout: float = 15.0) -> bool:
    """刷新作业列表页（F5），让“未交 → 待批阅/已完成”的状态变化立即生效。"""
    win = find_edge_window()
    if win is None:
        return False
    try:
        focus_edge(win)
        checkpoint()
        pyautogui.press("f5")
    except TaskStopped:
        raise
    except Exception as exc:
        log("刷新作业列表失败（忽略）: %s" % exc)
        return False
    # 给浏览器留出重新加载的时间，再等待列表重新出现
    for _ in range(6):
        checkpoint()
        time.sleep(0.4)
    deadline = time.time() + timeout
    while time.time() < deadline:
        checkpoint()
        win = find_edge_window()
        if win is not None:
            state, docs = get_state(win)
            if state == "list":
                try:
                    if list_rows(docs[DOC_LIST]):
                        time.sleep(0.6)   # 等状态文字渲染稳定
                        return True
                except Exception:
                    pass
        time.sleep(0.4)
    log("作业列表刷新超时，将继续使用去重记录跳过已处理作业")
    return False


# --------------------------------------------------------------------------
# 作业作答页
# --------------------------------------------------------------------------
def get_editors(main_doc):
    """返回 {题号: (left, top, width, height)}：每道题 UEditor iframe 文档的屏幕矩形。

    学习通作答页的 UIA 树中，“题目 N.” 分组节点可能全部排在编辑器 Document 之前
    （并非每个分组下嵌套自己的编辑器），按遍历顺序配对会把所有编辑器都算到最后
    一题上。因此这里改为按屏幕矩形包含关系配对：编辑器的矩形落在哪个“题目 N.”
    分组的矩形内，就属于第 N 题。
    """
    groups = []   # [(题号, left, top, width, height)]
    doc_rects = []
    for ch, _ in iter_controls(main_doc, 80):
        try:
            nm = (ch.Name or "").strip()
            r = ch.BoundingRectangle
            if ch.ControlTypeName == "GroupControl" and nm.startswith("题目 "):
                m = re.match(r"题目\s*(\d+)", nm)
                if m and r.width() > 50 and r.height() > 50:
                    groups.append((int(m.group(1)), r.left, r.top, r.width(), r.height()))
            elif ch.ControlTypeName == "DocumentControl":
                if r.width() > 100 and r.height() > 50:
                    doc_rects.append((r.left, r.top, r.width(), r.height()))
        except Exception:
            continue

    res = {}
    # 1) 几何配对：编辑器矩形完整落在某道题的分组矩形内
    for num, gl, gt, gw, gh in groups:
        if num in res:
            continue
        best = None
        for dl, dt, dw, dh in doc_rects:
            if dl >= gl - 8 and dt >= gt - 8 and dl + dw <= gl + gw + 8 and dt + dh <= gt + gh + 8:
                # 多个嵌套文档时取最外层/面积最大的那个
                area = dw * dh
                if best is None or area > best[0]:
                    best = (area, (dl, dt, dw, dh))
        if best is not None:
            res[num] = best[1]

    if res:
        return res

    # 2) 兜底：容器里没有分组矩形时，按纵向位置从上到下依次编号
    for i, rect in enumerate(sorted(doc_rects, key=lambda x: (x[1], x[0])), start=1):
        res[i] = rect
    return res


def get_question_groups(main_doc):
    """返回 {题号: GroupControl}：每道题的分组控件（含题干、选项、作答区）。"""
    res = {}
    for ch, _ in iter_controls(main_doc, 80):
        try:
            if ch.ControlTypeName != "GroupControl":
                continue
            nm = (ch.Name or "").strip()
            m = re.match(r"题目\s*(\d+)", nm)
            if not m:
                continue
            r = ch.BoundingRectangle
            if r.width() > 50 and r.height() > 50:
                res.setdefault(int(m.group(1)), ch)
        except Exception:
            continue
    return res


def get_total_questions(main_doc) -> int:
    """页面题目总数：题目分组编号与编辑器编号中的最大值（单选/判断没有编辑器）。"""
    nums = set(get_editors(main_doc)) | set(get_question_groups(main_doc))
    return max(nums) if nums else 0


def jump_to_question(main_doc, n: int) -> bool:
    """点击答题卡（右侧题号 1..N）跳转到第 n 题。"""
    target = None
    for ch, _ in iter_controls(main_doc, 80):
        try:
            if (ch.ControlTypeName == "ListItemControl"
                    and (ch.Name or "").strip() == str(n)):
                r = ch.BoundingRectangle
                # 答题卡题号位于页面右上方，纵向范围较小
                if r.width() > 5 and r.height() > 5 and r.top < 700:
                    target = r
                    break
        except Exception:
            continue
    if target is None:
        return False
    click_rect_center(target, pause=1.0)
    return True


def _scroll_page(steps: int) -> None:
    w, h = pyautogui.size()
    pyautogui.moveTo(int(w * 0.43), int(h * 0.5))
    pyautogui.scroll(steps)
    time.sleep(0.6)


def capture_question(n: int, rect, out_dir: Path) -> None:
    """把第 n 题（题干 + 编辑器）区域截图保存，便于人工核对。"""
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        sw, sh = pyautogui.size()
        l, t, w, h = rect
        box = (max(0, l - 60), max(0, t - 95), min(sw, l + w + 150), min(sh, t + h + 40))
        pyautogui.screenshot().crop(box).save(out_dir / ("question_%02d.png" % n))
    except Exception as exc:
        log("截图失败（忽略）: %s" % exc)


def fill_question(n: int, answer: str, shot_dir: Path | None, dry_run: bool = False) -> bool:
    """定位第 n 题编辑器 → 点击并键入答案。"""
    checkpoint()
    win, docs, state = wait_for_state("work", timeout=3)
    if state != "work":
        log("当前不在作业作答页，无法填写第 %d 题" % n)
        return False
    main = docs[DOC_WORK]
    jump_to_question(main, n)
    time.sleep(0.4)
    checkpoint()

    # 跳转后重新获取编辑器矩形
    win, docs, state = wait_for_state("work", timeout=3)
    editors = get_editors(docs[DOC_WORK])
    if n not in editors:
        log("未找到第 %d 题的编辑器（页面结构可能不同）" % n)
        return False
    l, t, w, h = editors[n]
    sw, sh = pyautogui.size()
    # 若编辑器不在可视区域，用滚轮调整
    for _ in range(6):
        checkpoint()
        if 105 <= t and t + 20 <= sh:
            break
        _scroll_page(-5 if t + 20 > sh else 5)
        win, docs, state = wait_for_state("work", timeout=3)
        editors = get_editors(docs[DOC_WORK])
        if n not in editors:
            break
        l, t, w, h = editors[n]
    if t < 105 or t + 20 > sh:
        log("第 %d 题编辑器不在可视区域内，跳过" % n)
        return False

    click_x = l + int(w * 0.35)
    click_y = t + min(60, max(20, h // 3))
    if dry_run:
        log("[dry-run] 将在 (%d, %d) 键入第 %d 题答案（%d 字）" % (click_x, click_y, n, len(answer)))
        return True

    screen_click(click_x, click_y, pause=0.35)
    checkpoint()
    # 先清空编辑器里已有的内容（重复运行不会叠加旧答案）
    pyautogui.hotkey("ctrl", "a")
    time.sleep(0.15)
    pyautogui.press("delete")
    time.sleep(0.15)
    type_unicode(answer)
    time.sleep(0.6)
    if shot_dir is not None:
        capture_question(n, (l, t, w, h), shot_dir)
    log("第 %d 题已填写（%d 字）" % (n, len(answer)))
    return True


def select_choice(n: int, letters: str, multi: bool = False, dry_run: bool = False) -> bool:
    """单选题/多选题/判断题：点击第 n 题分组内对应字母的选项。"""
    checkpoint()
    win, docs, state = wait_for_state("work", timeout=3)
    if state != "work":
        log("当前不在作业作答页，无法作答第 %d 题" % n)
        return False
    jump_to_question(docs[DOC_WORK], n)
    time.sleep(0.45)
    win, docs, state = wait_for_state("work", timeout=3)
    if state != "work":
        return False
    main = docs[DOC_WORK]
    group = get_question_groups(main).get(n)
    if group is None:
        log("未找到第 %d 题的题目分组，跳过" % n)
        return False

    # 把题目分组滚动到可视区域
    sw, sh = pyautogui.size()
    for _ in range(6):
        checkpoint()
        try:
            r = group.BoundingRectangle
            if r.top >= 105 and r.top + min(r.height(), 120) < sh:
                break
        except Exception:
            break
        _scroll_page(-5 if r.top + 120 > sh else 5)
        win, docs, state = wait_for_state("work", timeout=3)
        if state != "work":
            return False
        main = docs[DOC_WORK]
        group = get_question_groups(main).get(n) or group

    # 收集该题下的选项控件（RadioButton / CheckBox）
    opts = []
    stack = [(group, 0)]
    while stack:
        ctrl, depth = stack.pop()
        if depth > 12:
            continue
        try:
            kids = ctrl.GetChildren()
        except Exception:
            kids = []
        for ch in kids:
            try:
                if ch.ControlTypeName in ("RadioButtonControl", "CheckBoxControl"):
                    opts.append(ch)
            except Exception:
                pass
            stack.append((ch, depth + 1))

    targets = []
    for letter in (letters or "").upper():
        hit = None
        for o in opts:
            nm = (o.Name or "").strip()
            if re.match(r"^%s(?![A-Za-z])" % re.escape(letter), nm):
                hit = o
                break
        if hit is not None:
            targets.append((letter, hit))
    if len(targets) < len([c for c in (letters or "").upper() if c.strip()]):
        log("第 %d 题：未找到选项 %s（页面选项：%s）"
            % (n, letters, "、".join((o.Name or "")[:12] for o in opts)))
        return False
    if dry_run:
        log("[dry-run] 第 %d 题将点击选项 %s" % (n, letters))
        return True
    for letter, ctl in targets:
        click_rect_center(ctl.BoundingRectangle, pause=0.35)
    log("第 %d 题已选择 %s" % (n, letters))
    time.sleep(0.3)
    return True


def answer_question(item: dict, shot_dir, dry_run: bool = False) -> bool:
    """按题型作答一条答案计划：选择/判断题点选项，填空/简答键入编辑器。"""
    n = int(item["no"])
    kind = question_kind(item.get("qtype") or "简答")
    if kind in ("single", "multi", "judge"):
        return select_choice(n, str(item.get("answer") or ""), multi=(kind == "multi"), dry_run=dry_run)
    return fill_question(n, item.get("answer") or "", shot_dir, dry_run=dry_run)


def save_draft() -> bool:
    """点击页面右上角「暂时保存」——只保存草稿，代码中不存在点击「提交」的逻辑。"""
    win, docs, state = wait_for_state("work", timeout=3)
    if state != "work":
        log("当前不在作业作答页，无法保存")
        return False
    main = docs[DOC_WORK]
    for ch, _ in iter_controls(main, 40):
        try:
            if ch.ControlTypeName == "HyperlinkControl" and (ch.Name or "").strip() == "暂时保存":
                r = ch.BoundingRectangle
                if r.width() > 10 and r.height() > 10:
                    click_rect_center(r, pause=1.2)
                    log("已点击「暂时保存」，请留意页面提示是否显示“保存成功”")
                    return True
        except Exception:
            continue
    log("未找到「暂时保存」按钮（可能已保存过或作业已提交）")
    return False


def _click_leave_dialog() -> bool:
    """浏览器“离开此页”确认框：尝试点击“离开 / Leave”。"""
    root = auto.GetRootControl()
    try:
        for w in root.GetChildren():
            if "Edge" not in (w.Name or ""):
                continue
            for ch, _ in iter_controls(w, 30):
                try:
                    if ch.ControlTypeName == "ButtonControl" and (ch.Name or "").strip() in ("离开", "Leave"):
                        r = ch.BoundingRectangle
                        if r.width() > 5:
                            click_rect_center(r, pause=0.6)
                            return True
                except Exception:
                    continue
    except Exception:
        pass
    return False


def back_to_list(timeout: float = 12.0) -> bool:
    """从作答页返回作业列表页（Alt+Left）。"""
    pyautogui.hotkey("alt", "left")
    end = time.time() + timeout
    tried_enter = False
    tried_btn = False
    while time.time() < end:
        checkpoint()
        time.sleep(0.5)
        win = find_edge_window()
        if win is None:
            continue
        state, docs = get_state(win)
        if state == "list":
            return True
        if not tried_btn:
            tried_btn = True
            if _click_leave_dialog():
                time.sleep(1.0)
                continue
        # 兼容未暴露 UIA 的浏览器原生确认框：对话框默认焦点通常在“离开”
        if not tried_enter and time.time() > end - timeout + 2.0:
            tried_enter = True
            pyautogui.press("enter")
            time.sleep(0.8)
    return False


# --------------------------------------------------------------------------
# 剪贴板（读取“全选复制”的整页文本）
# --------------------------------------------------------------------------
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_CLIP_READY = False
kernel32 = ctypes.windll.kernel32


def _init_clipboard_api() -> None:
    global _CLIP_READY
    if _CLIP_READY:
        return
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    _CLIP_READY = True


def clipboard_get_text() -> str:
    """读取剪贴板文本（CF_UNICODETEXT）；读取失败返回空字符串。"""
    _init_clipboard_api()
    for _ in range(6):
        if user32.OpenClipboard(None):
            try:
                handle = user32.GetClipboardData(_CF_UNICODETEXT)
                if not handle:
                    return ""
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    return ""
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    kernel32.GlobalUnlock(handle)
            finally:
                user32.CloseClipboard()
        time.sleep(0.08)
    return ""


def clipboard_set_text(text: str) -> bool:
    """写入剪贴板文本；失败返回 False。"""
    _init_clipboard_api()
    for _ in range(6):
        if user32.OpenClipboard(None):
            try:
                user32.EmptyClipboard()
                size = (len(text) + 1) * ctypes.sizeof(ctypes.c_wchar)
                handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, size)
                if not handle:
                    return False
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    kernel32.GlobalFree(handle)
                    return False
                ctypes.memmove(ptr, ctypes.create_unicode_buffer(text), size)
                kernel32.GlobalUnlock(handle)
                if not user32.SetClipboardData(_CF_UNICODETEXT, handle):
                    kernel32.GlobalFree(handle)
                    return False
                return True
            finally:
                user32.CloseClipboard()
        time.sleep(0.08)
    return False


# --------------------------------------------------------------------------
# 读取页面题干：优先“剪贴板复制整页文本”，失败时用 Windows 自带 OCR 识别截图
# --------------------------------------------------------------------------
def _neutral_click_point(main_doc, editors):
    """在作答页内找一个不在编辑器里的空白点击点（用于聚焦页面而不影响作答）。"""
    r = main_doc.BoundingRectangle
    lefts = [e[0] for e in (editors or {}).values() if e[2] > 50]
    x = (min(lefts) - 24) if lefts else (r.left + 30)
    x = max(r.left + 8, min(x, r.left + r.width() - 8))
    y = r.top + min(420, max(120, r.height() // 3))
    y = max(r.top + 10, min(y, r.top + r.height() - 10))
    return int(x), int(y)


def copy_page_text(main_doc, editors) -> str:
    """聚焦页面后 Ctrl+A / Ctrl+C，把整页文本复制出来再读取（会恢复原剪贴板文本）。"""
    old_clip = clipboard_get_text()
    clipboard_set_text("")
    x, y = _neutral_click_point(main_doc, editors)
    try:
        screen_click(x, y, pause=0.25)
        pyautogui.hotkey("ctrl", "a")
        time.sleep(0.25)
        pyautogui.hotkey("ctrl", "c")
        time.sleep(0.6)
        text = clipboard_get_text()
        screen_click(x, y, pause=0.15)   # 取消全选
    except TaskStopped:
        raise
    except Exception as exc:
        log("复制页面文本失败: %s" % exc)
        text = ""
    if old_clip:
        clipboard_set_text(old_clip)
    return text or ""


_OCR_PS = r'''param([Parameter(Mandatory=$true)][string]$ManifestPath)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType = WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime] | Out-Null

$parsedPaths = Get-Content -LiteralPath $ManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$paths = @()
foreach ($item in $parsedPaths) { $paths += [string]$item }
$lang = New-Object Windows.Globalization.Language("zh-Hans-CN")
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if ($null -eq $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
$results = @()
if ($null -eq $engine) {
    foreach ($p in $paths) { $results += @{ ok = $false; text = ""; error = "no ocr engine" } }
    @{ ok = $false; results = @($results) } | ConvertTo-Json -Compress -Depth 5
    exit 0
}
foreach ($p in $paths) {
    try {
        $imgPath = ([string]$p).Replace('/', '\')
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($imgPath)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $ocr = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $lines = @()
        foreach ($ln in $ocr.Lines) { $lines += $ln.Text }
        $stream.Dispose()
        $results += @{ ok = $true; text = ($lines -join "`n"); lines = @($lines) }
    } catch {
        $results += @{ ok = $false; text = ""; lines = @(); error = $_.Exception.Message }
    }
}
@{ ok = $true; results = @($results) } | ConvertTo-Json -Compress -Depth 5
'''


def ocr_images(paths) -> list:
    """用 Windows 10/11 自带的 Windows.Media.Ocr 批量识别图片文字（中文）。"""
    paths = [str(Path(p)) for p in paths]
    if not paths:
        return []
    if sys.platform != "win32":
        log("OCR 仅支持 Windows 10/11，已跳过")
        return [""] * len(paths)
    ps1 = manifest = None
    try:
        tmpdir = Path(tempfile.gettempdir())
        ps1 = tmpdir / ("chaoxing_ocr_%d.ps1" % os.getpid())
        manifest = tmpdir / ("chaoxing_ocr_%d.json" % os.getpid())
        ps1.write_text(_OCR_PS, encoding="utf-8-sig")
        manifest.write_text(json.dumps(paths, ensure_ascii=False), encoding="utf-8")
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
               "-File", str(ps1), "-ManifestPath", str(manifest)]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        proc = subprocess.run(cmd, capture_output=True, timeout=240,
                              stdin=subprocess.DEVNULL, creationflags=creationflags)
        out = proc.stdout.decode("utf-8", "replace").strip()
        data = None
        for line in reversed(out.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    data = json.loads(line)
                    break
                except Exception:
                    continue
        if not data:
            log("OCR 未返回有效结果: %s" % (proc.stderr.decode("utf-8", "replace")[:120] or out[:120]))
            return [""] * len(paths)
        results = data.get("results") or []
        if isinstance(results, dict):
            results = [results]
        texts = []
        for i in range(len(paths)):
            if i < len(results) and isinstance(results[i], dict) and results[i].get("ok"):
                texts.append(results[i].get("text") or "")
            else:
                err = results[i].get("error") if i < len(results) and isinstance(results[i], dict) else ""
                if i == 0 and err:
                    log("OCR 识别失败: %s" % err)
                texts.append("")
        return texts
    except Exception as exc:
        log("OCR 调用失败: %s" % exc)
        return [""] * len(paths)
    finally:
        for f in (ps1, manifest):
            try:
                if f is not None and f.exists():
                    f.unlink()
            except Exception:
                pass


def ocr_question_stems(main_doc, numbers) -> dict:
    """逐题跳到可视区域，截取编辑器上方的题干区域并 OCR。返回 {题号: 题干}。"""
    out = {}
    numbers = list(numbers)
    if not numbers:
        return out
    tmpdir = Path(tempfile.mkdtemp(prefix="chaoxing_stems_"))
    files = []
    sw, sh = pyautogui.size()
    try:
        for n in numbers:
            checkpoint()
            ui_step("正在截取第 %d 题的题干，准备 OCR 识别…" % n)
            jump_to_question(main_doc, n)
            time.sleep(0.45)
            win, docs, state = wait_for_state("work", timeout=3)
            if state != "work":
                continue
            main = docs[DOC_WORK]
            editors = get_editors(main)
            if n not in editors:
                continue
            l, t, w, h = editors[n]
            for _ in range(5):
                if t >= 150:
                    break
                _scroll_page(5)
                win, docs, state = wait_for_state("work", timeout=3)
                if state != "work":
                    break
                editors = get_editors(docs[DOC_WORK])
                if n in editors:
                    l, t, w, h = editors[n]
            if t < 60:
                continue
            top = max(0, t - 140)
            bottom = max(top + 16, t - 2)
            left = max(0, l - 75)
            right = min(sw, l + w + 40)
            try:
                p = tmpdir / ("stem_%02d.png" % n)
                pyautogui.screenshot().crop((left, top, right, bottom)).save(p)
                files.append((n, p))
            except Exception as exc:
                log("题干截图失败（第 %d 题）: %s" % (n, exc))
        if not files:
            return out
        log("已截取 %d 道题的题干区域，正在用 Windows OCR 识别…" % len(files))
        texts = ocr_images([p for _, p in files])
        for (n, _p), raw in zip(files, texts):
            cleaned = clean_ocr_stem(raw)
            if len(cleaned) >= 4:
                out[n] = cleaned
        return out
    finally:
        try:
            for f in tmpdir.glob("*"):
                f.unlink()
            tmpdir.rmdir()
        except Exception:
            pass


def read_page_stems(main_doc, total: int, source: str = "auto", numbers=None):
    """读取作答页各题题干，返回 (stems, qtypes)。

    source: "auto" = 先剪贴板复制整页文本，缺失的题再用 OCR 兜底；
            "clipboard" / "ocr" = 只用其中一种。
    """
    numbers = sorted(numbers if numbers is not None else range(1, total + 1))
    stems, qtypes, options = {}, {}, {}
    editors = get_editors(main_doc)

    if source in ("auto", "clipboard"):
        text = copy_page_text(main_doc, editors)
        parsed = parse_questions_from_text(text) if text else {}
        got = {n: v for n, v in parsed.items() if 1 <= n <= total and (v.get("text") or "").strip()}
        for n, v in got.items():
            stems[n] = clean_question_text(v["text"])
            qtypes[n] = v.get("qtype") or "简答"
            opts = v.get("options") or {}
            if opts:
                options[n] = opts
        log("剪贴板读取题干: %d/%d 道" % (len([n for n in numbers if n in stems]), len(numbers)))

    missing = [n for n in numbers if n not in stems]
    if missing and source in ("auto", "ocr"):
        ocr_res = ocr_question_stems(main_doc, missing)
        for n, txt in ocr_res.items():
            stems[n] = txt
            qtypes.setdefault(n, "简答")
        log("OCR 识别题干: %d/%d 道" % (len([n for n in missing if n in stems]), len(missing)))
    elif missing and source == "clipboard":
        log("剪贴板未读取到 %d 道题的题干（可改用 --stem-source auto/ocr）" % len(missing))
    return stems, qtypes, options


# --------------------------------------------------------------------------
# 答案计划：题库优先 → 智能搜题 → 汇总
# --------------------------------------------------------------------------
def parse_number_spec(spec: str):
    """解析 "1,3,5" / "4-6" 形式的题号列表，返回 set[int]。"""
    wanted = set()
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > b:
                a, b = b, a
            wanted.update(range(a, b + 1))
        elif part.isdigit():
            wanted.add(int(part))
        else:
            raise SystemExit("无法解析题号: %r" % part)
    return wanted


def build_answer_plan(main_doc, total: int, bank_questions, args, course: str, bank_path=None):
    """为页面上的每道题准备答案：题库优先（所有题型），未命中的走智能搜题并自动纳入题库。"""
    wanted = parse_number_spec(args.only) if getattr(args, "only", None) else set(range(1, total + 1))
    wanted = {n for n in wanted if 1 <= n <= total}
    numbers = sorted(wanted)
    if not numbers:
        return []

    ui_step("正在读取页面题干（共 %d 道题）…" % len(numbers))
    stems, qtypes, optmap = read_page_stems(main_doc, total, source=getattr(args, "stem_source", "auto"),
                                            numbers=numbers)
    solver_mode = getattr(args, "solver", "auto")
    solver = None
    if solver_mode != "bank":
        try:
            solver = SmartSolver(
                solver_mode=solver_mode,
                use_search=not getattr(args, "no_search", False),
                use_cache=False,   # 缓存已关闭：新题直接写入题库复用
                cache_path=getattr(args, "cache", None),
                course=course or "",
                logger=lambda msg: log("搜题: " + msg),
            )
        except SolverError as exc:
            log("智能搜题初始化失败: %s" % exc)
            solver = None
    log("智能搜题通道: %s" % (solver.describe() if solver is not None else "仅题库（--solver bank）"))
    log("答案优先级: 题库(%d 条) → 智能搜题 → 新题自动纳入题库" % len(bank_questions))

    by_no = {int(q["no"]): q for q in bank_questions}
    plan = []
    for idx, n in enumerate(numbers, start=1):
        checkpoint()
        stem = stems.get(n, "")
        qtype = qtypes.get(n, "简答")
        options = optmap.get(n) or {}
        kind = question_kind(qtype)
        item = {"no": n, "stem": stem, "qtype": qtype, "options": options, "kind": kind,
                "answer": None, "source": "", "bank_no": None, "error": ""}
        ui_step("正在准备答案 %d/%d：第 %d 题（%s）%s"
                % (idx, len(numbers), n, qtype, "…" if stem else ""))

        if stem:
            # 1) 题库优先：全部题型都先查题库（选择题按字母答案，有选项记录时按选项文字重映射）
            m = match_bank(bank_questions, stem)
            bank_ans = ""
            if m:
                b_item = m["item"]
                if kind in ("single", "multi", "judge"):
                    bank_ans = normalize_bank_choice(b_item.get("answer", ""), kind)
                    if bank_ans:
                        bank_ans = remap_choice_answer(bank_ans, b_item.get("options") or {},
                                                       options, kind)
                else:
                    bank_ans = str(b_item.get("answer") or "").strip()
                if not bank_ans:
                    log("题库第 %s 条答案与本题题型不兼容，忽略并改走智能搜题" % b_item.get("no"))
                    m = None
            if m and bank_ans:
                item.update(answer=bank_ans,
                            source="题库(相似度%.0f%%)" % (m["score"] * 100),
                            bank_no=int(m["item"]["no"]))
            # 2) 题库未命中 → 智能搜题（题库 > 智能体 > 网页搜索摘要）
            elif solver is not None:
                if kind in ("single", "multi", "judge") and len(options) < 2:
                    item["error"] = "选择题未读取到选项，无法智能作答"
                else:
                    try:
                        rec = solver.solve(stem, qtype=qtype, options=options or None)
                        ans = rec["answer"]
                        item.update(answer=ans,
                                    source=("缓存·" if rec.get("cached") else "") + rec["source"])
                        if rec.get("cached"):
                            log("提示：当前配置仍启用了旧缓存，建议在 config.json 把 cache.enabled 设为 false")
                        # 3) 新题自动写入题库，下次直接命中、不再消耗 token
                        if not getattr(args, "dry_run", False) and not getattr(args, "no_learn", False):
                            learned = learn_question_to_bank(bank_path, bank_questions, stem, qtype,
                                                             kind, options, ans, rec)
                            if learned:
                                log("新题已纳入题库（第 %s 条）：%s"
                                    % (learned["no"], learned["question"][:36]))
                    except Exception as exc:
                        item["error"] = "题库未命中，智能搜题失败: %s" % exc
            else:
                item["error"] = "题库未命中，且未启用智能搜题（--solver bank）"
        else:
            q = by_no.get(n)
            if q and kind in ("text",):
                item.update(answer=q["answer"], source="题库(按题号，题干未读取)", bank_no=n)
            elif solver is not None:
                item["error"] = "题干未读取成功，无法智能搜题（可重跑或改用 --stem-source auto）"
            else:
                item["error"] = "未读取到题干，题库中也没有第 %d 题的答案" % n
        plan.append(item)
    return plan


def summarize_plan(plan) -> tuple:
    """打印每道题的答案来源与缺失情况，返回 (可用数, 缺失数)。"""
    ok = [p for p in plan if p["answer"]]
    bad = [p for p in plan if not p["answer"]]
    kinds = {}
    for p in ok:
        k = p["source"].split("(")[0]
        kinds[k] = kinds.get(k, 0) + 1
    detail = "，".join("%s×%d" % (k, v) for k, v in kinds.items()) or "无"
    log("答案准备情况: %d/%d 道可用（%s）" % (len(ok), len(plan), detail))
    for p in plan:
        if p["answer"]:
            log("  第 %d 题: [%s] %d 字" % (p["no"], p["source"], len(p["answer"])))
        else:
            log("  第 %d 题: [无答案] %s" % (p["no"], p["error"] or "未知原因"))
    return len(ok), len(bad)


# --------------------------------------------------------------------------
# 题库
# --------------------------------------------------------------------------
def load_bank(path: Path):
    if not path.exists():
        raise SystemExit("题库文件不存在: %s" % path)
    data = json.loads(path.read_text(encoding="utf-8"))
    qs = data.get("questions") or []
    if not qs:
        raise SystemExit("题库为空: %s" % path)
    clean = []
    for q in qs:
        if "no" not in q or "answer" not in q:
            raise SystemExit("题库条目缺少 no/answer 字段: %r" % (q,))
        clean.append(q)
    clean.sort(key=lambda x: int(x["no"]))
    return data, clean


def normalize_bank_choice(answer: str, kind: str) -> str:
    """把题库里选择题/判断题的答案规范成选项字母；无法识别返回空串。"""
    ans = str(answer or "").strip()
    if not ans:
        return ""
    if kind == "judge":
        compact = re.sub(r"\s+", "", ans).upper()
        if compact in ("A", "对", "正确", "√", "T", "TRUE", "是"):
            return "A"
        if compact in ("B", "错", "错误", "×", "F", "FALSE", "否"):
            return "B"
        return ""
    if kind in ("single", "multi"):
        letters = sorted(set(re.findall(r"[A-H]", ans.upper())))
        if not letters:
            return ""
        return "".join(letters) if kind == "multi" else letters[0]
    return ans


def remap_choice_answer(answer: str, bank_options: dict, page_options: dict, kind: str) -> str:
    """题库记录过选项内容时，按选项文字把旧字母映射到当前页面选项字母（防选项乱序）。"""
    if not bank_options or not page_options or kind not in ("single", "multi", "judge"):
        return answer
    bank_norm = {str(k).upper(): normalize_text(str(v)) for k, v in bank_options.items() if str(v).strip()}
    page_norm = {str(k).upper(): normalize_text(str(v)) for k, v in page_options.items() if str(v).strip()}
    if not bank_norm or not page_norm:
        return answer
    mapped = []
    for ch in answer:
        bt = bank_norm.get(ch)
        if not bt:
            return answer
        hit = next((pk for pk, pv in page_norm.items() if pv == bt), None)
        if hit is None:
            hit = next((pk for pk, pv in page_norm.items() if pv and (bt in pv or pv in bt)), None)
        if hit is None:
            return answer
        mapped.append(hit)
    if kind in ("single", "judge"):
        return mapped[0]
    return "".join(sorted(set(mapped)))


def learn_question_to_bank(bank_path, bank_questions, stem: str, qtype: str, kind: str,
                           options: dict, answer: str, rec: dict):
    """智能搜题得到答案后，把这道题追加写入题库文件（answers.json），供以后直接命中。

    返回写入的题库条目；跳过时返回 None。跳过情况：未指定题库路径、题干为空、题库已存在同题。
    """
    if not bank_path:
        return None
    cleaned = clean_question_text(stem or "")
    if len(cleaned) < 2 or not str(answer or "").strip():
        return None
    target = normalize_text(cleaned)
    for q in bank_questions:
        if normalize_text(q.get("question") or "") == target:
            return None
    path = Path(bank_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log("纳入题库失败（读取 %s 出错）: %s" % (path, exc))
        return None
    qs = data.get("questions") or []
    entry = {
        "no": max([int(q.get("no", 0)) for q in qs] + [0]) + 1,
        "type": qtype or "简答",
        "question": cleaned,
        "answer": str(answer).strip(),
        "source": rec.get("source", ""),
        "added_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "added_by": "auto",
    }
    if kind in ("single", "multi", "judge") and len(options or {}) >= 2:
        entry["options"] = {str(k): str(v) for k, v in options.items()}
    qs.append(entry)
    data["questions"] = qs
    data["updated_at"] = entry["added_at"]
    try:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        log("纳入题库失败（写入 %s 出错）: %s" % (path, exc))
        return None
    bank_questions.append(entry)
    return entry


def select_questions(questions, spec: str | None):
    if not spec:
        return questions
    wanted = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            wanted.update(range(int(a), int(b) + 1))
        else:
            wanted.add(int(part))
    return [q for q in questions if int(q["no"]) in wanted]


# --------------------------------------------------------------------------
# 子命令
# --------------------------------------------------------------------------
def cmd_detect(args) -> int:
    win = find_edge_window()
    if win is None:
        print("未找到 Microsoft Edge 窗口，请先打开 Edge 并进入学习通课程页面。")
        return 1
    state, docs = get_state(win)
    print("Edge 窗口标题: %s" % (win.Name or ""))
    print("页面文档: %s" % ", ".join(sorted(docs.keys())) if docs else "页面文档: (无)")
    if state == "list":
        rows = list_rows(docs[DOC_LIST])
        pending = [r for r in rows if is_pending_name(r["name"])]
        skipped = [r for r in rows if not is_pending_name(r["name"])]
        print("当前页面: 作业列表（共识别 %d 行，其中未交 %d 份，其他状态 %d 份）"
              % (len(rows), len(pending), len(skipped)))
        for r in pending:
            print("  - 未交: %s" % r["name"])
        for r in skipped:
            print("  - 跳过: %s" % r["name"])
        return 0
    if state == "work":
        eds = get_editors(docs[DOC_WORK])
        print("当前页面: 作业作答（识别到 %d 个题目编辑器，题号: %s）"
              % (len(eds), ", ".join(str(k) for k in sorted(eds)) or "无"))
        return 0
    print("当前页面: 不是学习通的作业列表/作答页（其他页面）")
    return 2


def cmd_list(args) -> int:
    win = find_edge_window()
    if win is None:
        print("未找到 Microsoft Edge 窗口。")
        return 1
    state, docs = get_state(win)
    if state != "list":
        print("当前不在作业列表页（state=%s）。请先进入课程「作业」列表。" % state)
        return 1
    rows = list_rows(docs[DOC_LIST])
    if not rows:
        print("未识别到作业行。")
        return 1
    for r in rows:
        mark = "未交" if is_pending_name(r["name"]) else (r["status"] or "其他")
        print(("%-12s " % mark) + r["name"])
    return 0


def cmd_fill(args) -> int:
    bank, questions = load_bank(Path(args.bank))
    win = find_edge_window()
    if win is None:
        print("未找到 Microsoft Edge 窗口。")
        return 1
    state, docs = get_state(win)
    if state != "work":
        print("当前不是“作业作答”页（state=%s）。请先在 Edge 中打开需要填写的作业。" % state)
        return 1
    focus_edge(win)
    total = get_total_questions(docs[DOC_WORK])
    if not total:
        print("未识别到任何题目（页面可能还没加载完），已终止。")
        return 1
    print("页面识别到 %d 道题。" % total)

    plan = build_answer_plan(docs[DOC_WORK], total, questions, args, bank.get("course", ""), bank_path=Path(args.bank))
    ok_ready, _bad = summarize_plan(plan)
    shot_dir = None if args.no_screenshot else (SCREENSHOT_DIR / time.strftime("%Y%m%d_%H%M%S"))
    filled = 0
    for item in plan:
        if not item["answer"]:
            continue
        if answer_question(item, shot_dir, dry_run=args.dry_run):
            filled += 1
    print("填写完成: %d/%d 道题（有答案 %d 道）。" % (filled, len(plan), ok_ready))
    if args.save and not args.dry_run:
        save_draft()
    else:
        print("未执行保存（未指定 --save）。请人工核对后自行点击「暂时保存」或「提交」。")
    return 0 if filled == len(plan) else 1


def cmd_auto(args) -> int:
    bank, questions = load_bank(Path(args.bank))
    win = find_edge_window()
    if win is None:
        print("未找到 Microsoft Edge 窗口。")
        return 1
    state, docs = get_state(win)
    if state == "work":
        print("当前在作业作答页，先返回作业列表…")
        if not back_to_list():
            print("返回作业列表失败，已终止。")
            return 1
        win = find_edge_window()
        state, docs = get_state(win)
    if state != "list":
        print("请先把 Edge 切到学习通课程的「作业」列表页。")
        return 1

    done = 0
    total_filled = 0
    processed = set()   # 本次运行已处理过的作业标题，防止列表状态未刷新时重复进入
    while True:
        win = find_edge_window()
        if win is None:
            print("未找到 Microsoft Edge 窗口，停止遍历。")
            break
        state, docs = get_state(win)
        if state != "list":
            print("当前不在作业列表页，停止遍历。")
            break
        pending = list_pending(docs[DOC_LIST], processed)
        print("剩余未交作业: %d 份" % len(pending))
        if not pending:
            break
        if args.max and done >= args.max:
            print("已达到 --max %d 份的上限。" % args.max)
            break
        target = pending[0]
        x, y, w, h = target["rect"]
        log("打开未交作业: %s" % target["name"])
        focus_edge(win)
        click_xy(x + w // 2, y + h // 2)
        win, docs, state = wait_for_state("work", timeout=15)
        if state != "work":
            print("打开作业失败或页面结构异常，停止。")
            break
        focus_edge(win)
        total = get_total_questions(docs[DOC_WORK])
        print("作业页识别到 %d 道题，题库 %d 道。" % (total, len(questions)))
        if not total:
            print("未识别到任何题目，停止。")
            break
        plan = build_answer_plan(docs[DOC_WORK], total, questions, args, bank.get("course", ""), bank_path=Path(args.bank))
        ok_ready, _bad = summarize_plan(plan)
        shot_dir = None if args.no_screenshot else (SCREENSHOT_DIR / ("auto_" + time.strftime("%Y%m%d_%H%M%S")))
        filled = 0
        for item in plan:
            if not item["answer"]:
                continue
            if answer_question(item, shot_dir, dry_run=args.dry_run):
                filled += 1
        total_filled += filled
        print("本份作业填写完成: %d 道题（有答案 %d 道）。" % (filled, ok_ready))
        if args.save and not args.dry_run:
            save_draft()
        else:
            print("未执行保存（未指定 --save）。请人工核对后自行点击「暂时保存」或「提交」。")
        if args.dry_run:
            break
        if not args.save:
            done += 1
            print("未指定 --save，为避免答案被覆盖/状态变化，自动模式仅处理第一份作业。")
            break
        processed.add(title_key(target["name"]))
        if not back_to_list():
            print("返回作业列表失败，停止。")
            break
        # 刷新列表，让刚保存的作业状态（待批阅/已完成）立即生效
        refresh_list_page()
        done += 1
    print("自动模式结束，共处理 %d 份作业，填写 %d 道题。" % (done, total_filled))
    return 0


def launch_browser(url: str = "https://i.chaoxing.com") -> bool:
    """启动 Edge（或系统默认浏览器）打开学习通网站。"""
    cands = []
    try:
        exe = shutil.which("msedge")
        if exe:
            cands.append(exe)
    except Exception:
        pass
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData"):
        base = os.environ.get(env)
        if base:
            cands.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
    for p in cands:
        try:
            if p and os.path.exists(p):
                subprocess.Popen([p, url])
                return True
        except Exception:
            continue
    try:
        os.startfile(url)  # 用系统默认浏览器打开
        return True
    except Exception:
        return False


def _gui_ask(prompt: str) -> str:
    """无控制台（--windowed 打包）时的原生弹窗确认：确定返回空串，取消返回 "q"。"""
    if sys.platform != "win32":
        return "q"
    try:
        text = prompt.replace("按【回车】继续", "点击「确定」继续").replace("按回车重试", "点击「确定」重试")
        r = ctypes.windll.user32.MessageBoxW(None, text, app_paths.APP_DISPLAY_NAME,
                                             0x00000001 | 0x00000040)  # MB_OKCANCEL | MB_ICONINFORMATION
        return "" if r == 1 else "q"
    except Exception:
        return "q"


def _ask_enter(prompt: str) -> str:
    """等待用户按回车。有悬浮窗时轮询键盘，使暂停/停止按钮在等待期间仍然有效。"""
    ctrl = _CONTROL
    if sys.stdin is None:
        return _gui_ask(prompt)
    try:
        if ctrl is None:
            return input(prompt).strip()
        print(prompt, end="", flush=True)
        try:
            import msvcrt
        except Exception:
            return input().strip()
        buf = []
        while True:
            if ctrl.is_stopped:
                print()
                return "q"
            ctrl.check()
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\r", "\n"):
                    print()
                    return "".join(buf).strip()
                if ch == "\x03":
                    print()
                    return "q"
                if ch == "\x08":
                    if buf:
                        buf.pop()
                        print("\b \b", end="", flush=True)
                    continue
                if ch in ("\x00", "\xe0"):
                    try:
                        msvcrt.getwch()
                    except Exception:
                        pass
                    continue
                buf.append(ch)
                print(ch, end="", flush=True)
            time.sleep(0.05)
    except (EOFError, KeyboardInterrupt, RuntimeError):
        return "q"


def _run_task(args) -> int:
    """一键模式的实际流程：检测/打开浏览器 → 引导进入作业列表 → 自动完成全部未交作业 → 暂时保存。"""
    try:
        bank, questions = load_bank(Path(args.bank))
    except SystemExit as exc:
        print(exc)
        _ui_finish(False, "题库读取失败", str(exc), level="error")
        return 1
    print("=" * 62)
    print("  学习通作业自动助手（一键版）  v%s" % VERSION)
    print("  说明：本程序只会点击「暂时保存」，绝不会点击「提交」")
    print("=" * 62)
    try:
        cands = detect_llm_candidates(load_config())
    except Exception:
        cands = []
    if cands:
        print("智能搜题：已就绪（%s）" % cands[0]["label"])
    else:
        print("智能搜题：未检测到大模型密钥，题库外的题目只能拼凑网页摘要，质量有限。")
    print("题库课程：%s（%d 道题）" % (bank.get("course", "未注明"), len(questions)))
    print()

    course = bank.get("course", "课程")
    ui_headline("正在检查浏览器…")
    ui_step("正在检测已打开的 Edge 与学习通页面")

    # ---------- 第一步：让浏览器停在“作业列表”页 ----------
    win = find_edge_window()
    if win is None:
        print("没有发现已打开的 Edge 浏览器，正在为你打开学习通…")
        ui_headline("正在打开浏览器…")
        ui_step("请稍候，正在启动 Edge 并打开 https://i.chaoxing.com")
        if launch_browser():
            time.sleep(5)
        else:
            print("自动打开浏览器失败，请手动打开 Edge 并访问 https://i.chaoxing.com")
    abort = None   # (headline, detail, level)
    while True:
        checkpoint()
        win = find_edge_window()
        state, docs = ("none", {})
        if win is not None:
            state, docs = get_state(win)
        if state == "list":
            # 先刷新一次列表，避免浏览器缓存着旧的“未交”状态导致重复进入已完成作业
            ui_headline("正在刷新作业列表…")
            ui_step("确认每份作业的最新状态（未交 / 待批阅 / 已完成）")
            refresh_list_page()
            break
        if state == "work":
            print("检测到你已打开某份作业，正在返回作业列表…")
            ui_headline("正在返回作业列表…")
            ui_step("检测到当前在作业作答页，先回到列表再统一处理未交作业")
            focus_edge(win)
            if back_to_list():
                ui_headline("正在刷新作业列表…")
                ui_step("确认每份作业的最新状态（未交 / 待批阅 / 已完成）")
                refresh_list_page()
                break
            print("无法自动返回作业列表，将直接完成当前这一份。")
            break
        if state == "none":
            print("\n[需要你操作 1/2] 请打开 Microsoft Edge，访问 https://i.chaoxing.com 并登录学习通。")
        else:
            print("\n[需要你操作 2/2] 请在浏览器里：进入《%s》课程 → 点「作业」→ 停在作业列表页面。"
                  % course)
        ui_headline("等待你操作")
        if state == "none":
            ui_step("请打开 Edge 并登录学习通；完成后回命令行窗口按【回车】继续")
        else:
            ui_step("请进入《%s》→「作业」→ 作业列表；完成后回命令行窗口按【回车】" % course)
        ans = _ask_enter("做好后回到这个窗口，按【回车】继续（输入 q 回车退出）：")
        if ans.lower() in ("q", "quit", "exit"):
            print("已退出。")
            abort = ("已退出", "你在等待阶段选择了退出，脚本没有改动任何页面。", "warn")
            break
        time.sleep(1.0)

    # ---------- 第二步：逐份打开未交作业 → 读题 → 作答 → 暂存 ----------
    done = 0
    total_filled = 0
    open_fail = 0
    processed = set()      # 本次运行已处理过的作业标题（去重，防止重复进入）
    current_title = ""
    current_key = ""

    while abort is None:
        checkpoint()
        win = find_edge_window()
        if win is None:
            print("浏览器窗口不见了，已停止。请重新双击 run.bat。")
            abort = ("浏览器窗口不见了", "请重新打开 Edge 并进入学习通作业列表后再运行。", "error")
            break
        state, docs = get_state(win)

        if state == "work":
            focus_edge(win)
            total = get_total_questions(docs[DOC_WORK])
            if not total:
                print("当前作业页没有识别到题目，请切回学习通「作业」列表页。")
                ui_headline("需要你操作")
                ui_step("当前作业页没有识别到题目，请切回作业列表后按回车重试")
                ans = _ask_enter("按回车重试（输入 q 退出）：")
                if ans.lower() in ("q", "quit", "exit"):
                    abort = ("已退出", "当前作业页没有识别到题目，已退出。", "warn")
                    break
                continue
            print("\n----------------------------------------------")
            print("开始作答：共 %d 道题（题库 %d 道）" % (total, len(questions)))
            if current_title:
                ui_headline("正在作答：%s" % current_title)
            else:
                ui_headline("正在作答当前作业")
            ui_progress(0, total)
            plan = build_answer_plan(docs[DOC_WORK], total, questions, args, bank.get("course", ""), bank_path=Path(args.bank))
            ok_ready, _bad = summarize_plan(plan)
            shot_dir = None if args.no_screenshot else (
                SCREENSHOT_DIR / ("run_" + time.strftime("%Y%m%d_%H%M%S")))
            filled = 0
            total_plan = len(plan)
            for idx, item in enumerate(plan, start=1):
                checkpoint()
                ui_headline("正在作答：%s（%d/%d 题）"
                            % (current_title or "当前作业", idx, total_plan))
                ui_step("第 %d 题 · %s"
                        % (int(item["no"]), item.get("source") or item.get("error") or "准备中"))
                if item["answer"]:
                    if answer_question(item, shot_dir, dry_run=args.dry_run):
                        filled += 1
                ui_progress(idx, total_plan)
            total_filled += filled
            print("这份作业填写完成：%d/%d 道（有答案 %d 道）。" % (filled, len(plan), ok_ready))
            if args.save and not args.dry_run and filled:
                ui_step("正在点击「暂时保存」（不会点提交）…")
                save_draft()
            elif not args.save:
                print("已按参数跳过「暂时保存」，请自己检查后手动保存。")
            done += 1
            if args.dry_run:
                break
            if current_title:
                processed.add(current_key)
            if not back_to_list():
                print("已停在当前作业页，请自己检查答案。")
                abort = ("无法返回作业列表", "已停在当前作业页，请人工检查答案并返回列表。", "warn")
                break
            # 关键修复：刷新列表并把刚写完的作业记入 processed，避免重复进入同一份作业
            print("刷新作业列表，确认「%s」状态已更新…" % (current_title or "当前作业"))
            ui_headline("正在刷新作业列表…")
            ui_step("已完成：%s（仅暂存，未提交）；刷新状态以跳过这份作业"
                    % (current_title or "当前作业"))
            refresh_list_page()
            current_title = ""
            current_key = ""
            continue

        if state != "list":
            print("\n当前页面不是学习通作业列表，请回到浏览器里的「作业」页面。")
            ui_headline("需要你操作")
            ui_step("请回到浏览器里的「作业」列表页面，完成后回命令行按回车")
            ans = _ask_enter("完成后按回车重试（输入 q 退出）：")
            if ans.lower() in ("q", "quit", "exit"):
                abort = ("已退出", "当前不在作业列表页，已退出。", "warn")
                break
            continue

        pending = list_pending(docs[DOC_LIST], processed)
        if not pending:
            print("\n作业列表里已经没有「未交」的作业了。")
            break
        if args.max and done >= args.max:
            print("已达到本次最多处理 %d 份的上限。" % args.max)
            break
        target = pending[0]
        current_title = target["title"] or target["name"]
        current_key = title_key(target["name"])
        print("\n发现 %d 份未交作业，正在打开：%s" % (len(pending), target["name"]))
        ui_headline("正在打开：%s" % current_title)
        ui_step("剩余未交 %d 份；正在点击作业列表中的这一行并等待作答页加载…" % len(pending))
        ui_progress(0, 0)
        x, y, w, h = target["rect"]
        focus_edge(win)
        click_xy(x + w // 2, y + h // 2)
        win, docs, state = wait_for_state("work", timeout=20)
        if state != "work":
            open_fail += 1
            print("没能自动打开这份作业（可能页面还没加载完）。")
            if open_fail >= 2:
                abort = ("打开作业失败", "连续两次没能打开作业，请检查浏览器页面后重新运行。", "error")
                break
            ui_headline("需要你操作")
            ui_step("请手动点开「%s」，然后回命令行窗口按回车" % current_title)
            ans = _ask_enter("请手动点开这份作业，然后按回车继续（输入 q 退出）：")
            if ans.lower() in ("q", "quit", "exit"):
                abort = ("已退出", "在手动打开作业阶段选择了退出。", "warn")
                break
            continue
        open_fail = 0

    if _CONTROL is not None and _CONTROL.is_stopped:
        raise TaskStopped()
    print("\n" + "=" * 62)
    print("结束：本次处理了 %d 份作业，共填写 %d 道题。" % (done, total_filled))
    if not args.dry_run:
        print("请回到浏览器检查答案；确认无误后自行点击页面上的【提交】。")
    print("=" * 62)
    if abort is not None:
        _ui_finish(False, abort[0], abort[1], level=abort[2])
        return 0 if abort[2] == "warn" else 1
    summary = "本次处理 %d 份作业，共填写 %d 道题。请到浏览器逐份检查后手动点「提交」。" % (done, total_filled)
    _ui_finish(True, ("全部完成" if done else "没有「未交」作业"), summary, level="success")
    return 0


def cmd_run(args) -> int:
    """傻瓜版一键模式入口：默认带悬浮控制窗（进度 + 暂停/开始·继续/停止）运行。"""
    global _CONTROL
    use_overlay = not getattr(args, "no_overlay", False)
    if (not use_overlay) or ControlPanel is None or TaskControl is None:
        if use_overlay and _PANEL_IMPORT_ERROR is not None:
            print("[提示] 悬浮窗不可用（%s），将以命令行模式运行。" % _PANEL_IMPORT_ERROR)
        _CONTROL = None
        try:
            return _run_task(args)
        except TaskStopped:
            return 0

    ctrl = TaskControl()
    try:
        panel = ControlPanel(ctrl, version=VERSION)
    except Exception as exc:
        print("[提示] 悬浮窗创建失败（%s），将以命令行模式运行。" % exc)
        _CONTROL = None
        try:
            return _run_task(args)
        except TaskStopped:
            return 0

    _CONTROL = ctrl
    result = {"rc": 0}

    def worker():
        # 悬浮窗模式下任务跑在子线程里，uiautomation 依赖 COM，必须在本线程先 CoInitialize
        # （否则报 WinError -2147221008 尚未调用 CoInitialize / 无法加载 UIAutomationCore.dll）
        try:
            with auto.UIAutomationInitializerInThread():
                result["rc"] = _run_task(args)
            if ctrl.is_stopped and not ctrl.is_finished:
                ctrl.finish(False, "已停止",
                            "你点击了「停止」，脚本已中断。当前页面保持原样，请人工检查。",
                            level="warn")
        except TaskStopped:
            ctrl.finish(False, "已停止",
                        "你点击了「停止」，脚本已中断。当前页面保持原样，请人工检查。",
                        level="warn")
            result["rc"] = 0
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            ctrl.finish(False, "脚本出错", "%s: %s" % (type(exc).__name__, exc), level="error")
            result["rc"] = 1

    t = threading.Thread(target=worker, name="chaoxing-run", daemon=True)
    t.start()
    try:
        panel.run()
    except KeyboardInterrupt:
        ctrl.stop()
        result["rc"] = 0
    finally:
        if t.is_alive():
            ctrl.stop()
            t.join(timeout=2.0)
        _CONTROL = None
    return result.get("rc", 0)


def cmd_export(args) -> int:
    win = find_edge_window()
    if win is None:
        print("未找到 Microsoft Edge 窗口。")
        return 1
    state, docs = get_state(win)
    if state != "work":
        print("当前不是“作业作答”页（state=%s）。" % state)
        return 1
    focus_edge(win)
    eds = get_editors(docs[DOC_WORK])
    if not eds:
        print("未识别到题目编辑器。")
        return 1
    out_dir = SCREENSHOT_DIR / ("questions_" + time.strftime("%Y%m%d_%H%M%S"))
    out_dir.mkdir(parents=True, exist_ok=True)
    for n in sorted(eds):
        jump_to_question(docs[DOC_WORK], n)
        time.sleep(0.4)
        win, docs, state = wait_for_state("work", timeout=3)
        if state != "work":
            continue
        eds2 = get_editors(docs[DOC_WORK])
        if n not in eds2:
            continue
        l, t, w, h = eds2[n]
        sw, sh = pyautogui.size()
        if t < 105 or t + 20 > sh:
            _scroll_page(-5 if t + 20 > sh else 5)
            win, docs, state = wait_for_state("work", timeout=3)
            eds2 = get_editors(docs[DOC_WORK])
            if n not in eds2:
                continue
            l, t, w, h = eds2[n]
        capture_question(n, (l, t, w, h), out_dir)
        print("已导出第 %d 题截图" % n)
    print("题目截图已保存到: %s" % out_dir)
    return 0


def cmd_answers(args) -> int:
    bank, questions = load_bank(Path(args.bank))
    print("题库课程: %s    题目数: %d    创建日期: %s"
          % (bank.get("course", "未注明"), len(questions), bank.get("created_at", "未注明")))
    for q in questions:
        print("\n[第 %s 题][%s] %s" % (q["no"], q.get("type", "简答"), q.get("question", "")))
        print(q["answer"])
    return 0


def cmd_solve(args) -> int:
    """单独测试智能搜题：直接传入题目文本，或从当前作答页读取题干。"""
    cfg = load_config()
    question = " ".join(args.question or []).strip()
    qtype = args.qtype or "简答"
    course = args.course or ""
    items = []
    if args.from_page or not question:
        win = find_edge_window()
        if win is None:
            print("未找到 Microsoft Edge 窗口；也可以直接: solve \"题目文本\"")
            return 1
        state, docs = get_state(win)
        if state != "work":
            print("当前不是“作业作答”页（state=%s）；也可以直接: solve \"题目文本\"" % state)
            return 1
        focus_edge(win)
        total = get_total_questions(docs[DOC_WORK])
        if not total:
            print("未识别到任何题目。")
            return 1
        numbers = sorted(parse_number_spec(args.only)) if args.only else list(range(1, total + 1))
        stems, qtypes, optmap = read_page_stems(docs[DOC_WORK], total, source=args.stem_source,
                                                numbers=numbers)
        if not stems:
            print("未能读取到任何题干（可尝试 --stem-source ocr）。")
            return 1
        for n in sorted(stems):
            items.append((n, stems[n], qtypes.get(n, "简答"), optmap.get(n)))
        course = course or "未指定课程"
    else:
        items.append((1, clean_question_text(question), qtype, None))

    try:
        solver = SmartSolver(config=cfg, solver_mode=args.solver, use_search=not args.no_search,
                             use_cache=not args.no_cache, cache_path=args.cache, course=course,
                             logger=lambda m: log("搜题: " + m))
    except SolverError as exc:
        print("智能搜题初始化失败: %s" % exc)
        return 1
    print("智能搜题通道: %s" % solver.describe())

    rc = 0
    results = []
    for item in items:
        no, stem, qt, opts = item if len(item) == 4 else (item[0], item[1], item[2], None)
        try:
            rec = solver.solve(stem, qtype=qt, options=opts)
            results.append({"no": no, "question": stem, "qtype": qt, "answer": rec["answer"],
                            "source": rec["source"], "cached": bool(rec.get("cached"))})
            print("\n===== 第 %d 题 [%s] =====\n题目: %s\n来源: %s%s\n%s"
                  % (no, qt, stem, rec["source"], "（命中缓存）" if rec.get("cached") else "", rec["answer"]))
        except Exception as exc:
            rc = 1
            print("\n===== 第 %d 题 =====\n题目: %s\n[未获取到答案] %s" % (no, stem, exc))
    if args.json:
        print("\n" + json.dumps(results, ensure_ascii=False, indent=2))
    return rc


def cmd_config(args) -> int:
    """查看 / 初始化智能搜题配置，或写入大模型 API Key。"""
    cfg = load_config()
    if args.init:
        if DEFAULT_CONFIG_PATH.exists():
            print("配置文件已存在，未覆盖: %s" % DEFAULT_CONFIG_PATH)
        else:
            save_config(cfg)
            print("已生成配置文件: %s" % DEFAULT_CONFIG_PATH)
            print("可直接编辑其中的 llm.api_key / llm.provider，或运行: config --set-key deepseek sk-xxx")
        return 0
    if args.set_key:
        prov, key = args.set_key
        prov = prov.strip().lower()
        if prov == "custom":
            print("provider=custom 需要 base_url 和 model，请直接编辑 config.json 的 llm 字段。")
            return 1
        if prov not in PRESETS:
            print("不支持的 provider: %s（可选: %s）" % (prov, ", ".join(list(PRESETS) + ["custom"])))
            return 1
        if not DEFAULT_CONFIG_PATH.exists():
            save_config(cfg)
        cfg["llm"]["provider"] = prov
        cfg["llm"]["api_key"] = "" if prov == "ollama" else key.strip()
        save_config(cfg)
        print("已写入 %s" % DEFAULT_CONFIG_PATH)
        print("  provider = %s（%s）" % (prov, PRESETS[prov]["label"]))
        print("  默认模型 = %s" % PRESETS[prov]["model"])
        print("  api_key  = %s" % ("已保存" if cfg["llm"]["api_key"] else "无需（本地模型）"))
        return 0
    if args.clear_key:
        cfg["llm"]["provider"] = "auto"
        cfg["llm"]["api_key"] = ""
        save_config(cfg)
        print("已清空 provider/api_key，恢复自动探测: %s" % DEFAULT_CONFIG_PATH)
        return 0

    print("配置文件: %s%s" % (DEFAULT_CONFIG_PATH, "（存在）" if DEFAULT_CONFIG_PATH.exists() else "（不存在，使用默认配置）"))
    print("当前 llm.provider = %s" % (cfg["llm"].get("provider") or "auto"))
    print("网页搜索: %s（超时 %ss，最多取 %s 条摘要）"
          % ("开启" if cfg["search"].get("enabled", True) else "关闭",
             cfg["search"].get("timeout", 10), cfg["search"].get("max_results", 6)))
    print("旧答案缓存: %s（%s）" % ("开启" if cfg["cache"].get("enabled", False) else "关闭",
                                   DEFAULT_CACHE_PATH))
    if cfg["cache"].get("enabled", False):
        try:
            n_cache = len(AnswerCache(DEFAULT_CACHE_PATH).items)
            print("旧缓存题目数: %d" % n_cache)
        except Exception:
            pass
    else:
        print("旧缓存已停用：新题由智能搜题作答后自动写入题库 answers.json，不再写 solved_cache.json")
    print("\n可用的大模型通道（按优先级）:")
    cands = detect_llm_candidates(cfg, logger=lambda m: print("  [提示] " + m))
    if not cands:
        print("  （无）—— 未配置大模型 API Key。当前将只能使用“网页搜索摘要”降级作答。")
        print("  配置方法: python chaoxing_homework.py config --set-key deepseek sk-你的Key")
        print("  或设置环境变量 DEEPSEEK_API_KEY / DASHSCOPE_API_KEY / SILICONFLOW_API_KEY /")
        print("  MOONSHOT_API_KEY / ZHIPUAI_API_KEY / OPENAI_API_KEY，或安装 Ollama 本地模型。")
    for c in cands:
        print("  - %-28s 模型: %-28s 接口: %s  Key: %s"
              % (c["label"], c["model"], c["base_url"], "已配置" if c["api_key"] else "无需"))
    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def add_smart_args(p) -> None:
    p.add_argument("--solver", choices=["auto", "llm", "search", "bank"], default="auto",
                   help="智能搜题模式（默认 auto）：auto=题库→大模型(搜索增强)→网页摘要；"
                        "llm=仅大模型；search=仅网页搜索摘要；bank=仅题库")
    p.add_argument("--stem-source", choices=["auto", "clipboard", "ocr"], default="auto",
                   help="题干读取方式（默认 auto）：auto=先剪贴板复制整页文本、缺失题再用 OCR；"
                        "clipboard/ocr=只用其中一种")
    p.add_argument("--no-search", action="store_true", help="不做网页搜索（只用题库/大模型自身知识）")
    p.add_argument("--no-cache", action="store_true", help="不读取也不写入旧答案缓存（v2.4.0 起默认已关闭缓存）")
    p.add_argument("--cache", default=None, help="旧答案缓存文件路径（默认 solved_cache.json，已默认停用）")
    p.add_argument("--no-learn", action="store_true", help="智能搜题得到的新题不自动写入题库 answers.json")


def build_parser():
    p = argparse.ArgumentParser(
        prog="chaoxing_homework.py",
        description="学习通（超星）简答作业自动填写助手 v%s —— 检测 Edge 中的学习通页面并自动填写，"
                    "支持题库匹配与智能搜题，绝不点击「提交」。" % VERSION,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例:\n"
               "  python chaoxing_homework.py run              # 傻瓜版一键完成所有未交作业\n"
               "  python chaoxing_homework.py detect\n"
               "  python chaoxing_homework.py config --set-key deepseek sk-xxxx\n"
               "  python chaoxing_homework.py solve \"请简述STM32中GPIO的基本功能。\"\n"
               "  python chaoxing_homework.py fill --dry-run\n"
               "  python chaoxing_homework.py fill\n"
               "  python chaoxing_homework.py fill --save\n"
               "  python chaoxing_homework.py auto --save\n"
               "  python chaoxing_homework.py export\n"
               "  python chaoxing_homework.py answers\n")
    p.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("detect", help="检测 Edge 中学习通页面的状态（列表/作答页）")
    s.set_defaults(func=cmd_detect)

    s = sub.add_parser("list", help="列出作业列表中各作业及其状态")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("fill", help="填写当前已打开的“作业作答”页（题库优先，未命中自动搜题）")
    s.add_argument("--bank", default=str(DEFAULT_BANK), help="题库 JSON 路径（默认 answers.json）")
    s.add_argument("--only", default=None, help="只填写指定题号，如 1,3,5 或 4-6")
    s.add_argument("--save", action="store_true", help="填写后点击「暂时保存」（注意：不会点「提交」）")
    s.add_argument("--dry-run", action="store_true", help="只演示定位、读题与搜题，不真正键入/保存")
    s.add_argument("--no-screenshot", action="store_true", help="不保存填写后的题目截图")
    add_smart_args(s)
    s.set_defaults(func=cmd_fill)

    s = sub.add_parser("auto", help="从“作业列表”逐个打开所有“未交”作业并填写")
    s.add_argument("--bank", default=str(DEFAULT_BANK), help="题库 JSON 路径（默认 answers.json）")
    s.add_argument("--save", action="store_true", help="每份填写后点击「暂时保存」")
    s.add_argument("--dry-run", action="store_true", help="只演示，不真正键入/保存")
    s.add_argument("--max", type=int, default=2, help="最多处理几份作业（默认 2）")
    s.add_argument("--no-screenshot", action="store_true", help="不保存截图")
    add_smart_args(s)
    s.set_defaults(func=cmd_auto)

    s = sub.add_parser("solve", help="单独测试智能搜题（传入题目文字，或 --from-page 读取当前作答页）")
    s.add_argument("question", nargs="*", help="题目文本，例如 \"请简述STM32中GPIO的基本功能。\"")
    s.add_argument("--from-page", action="store_true", help="从当前打开的学习通作答页读取题干并搜题")
    s.add_argument("--only", default=None, help="配合 --from-page：只处理指定题号，如 1,3-5")
    s.add_argument("--course", default="", help="课程名称（用于提示大模型）")
    s.add_argument("--qtype", default="简答", help="题型（默认 简答）")
    s.add_argument("--stem-source", choices=["auto", "clipboard", "ocr"], default="auto",
                   help="配合 --from-page 的题干读取方式（默认 auto）")
    s.add_argument("--solver", choices=["auto", "llm", "search"], default="auto",
                   help="搜题模式（默认 auto）：auto=大模型(搜索增强)→网页摘要；llm=仅大模型；search=仅网页摘要")
    s.add_argument("--no-search", action="store_true", help="不做网页搜索")
    s.add_argument("--no-cache", action="store_true", help="不读写答案缓存")
    s.add_argument("--cache", default=None, help="答案缓存文件路径")
    s.add_argument("--json", action="store_true", help="额外输出 JSON 结果")
    s.set_defaults(func=cmd_solve)

    s = sub.add_parser("config", help="查看/初始化智能搜题配置，或写入大模型 API Key")
    s.add_argument("--init", action="store_true", help="生成 config.json（若不存在）")
    s.add_argument("--set-key", nargs=2, metavar=("PROVIDER", "KEY"),
                   help="写入 API Key，例如 --set-key deepseek sk-xxxx")
    s.add_argument("--clear-key", action="store_true", help="清空已保存的 provider/api_key，恢复自动探测")
    s.set_defaults(func=cmd_config)

    s = sub.add_parser("run", help="傻瓜版一键模式：自动打开浏览器并完成所有未交作业，带悬浮控制窗（推荐给非技术用户）")
    s.add_argument("--bank", default=str(DEFAULT_BANK), help="题库 JSON 路径（默认 answers.json）")
    s.add_argument("--max", type=int, default=99, help="最多处理几份作业（默认 99，即全部）")
    s.add_argument("--save", dest="save", action="store_true", default=True,
                   help="填写后自动点「暂时保存」（默认开启）")
    s.add_argument("--no-save", dest="save", action="store_false", help="填写后不保存，由人工手动保存")
    s.add_argument("--dry-run", action="store_true", help="只演示，不真正键入/保存")
    s.add_argument("--no-screenshot", action="store_true", help="不保存填写后的题目截图")
    s.add_argument("--no-overlay", action="store_true",
                   help="不显示悬浮控制窗（只使用命令行窗口；默认显示悬浮窗）")
    add_smart_args(s)
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("export", help="导出当前作答页每道题（题干+编辑器）截图，便于校对题库")
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("answers", help="在终端查看题库中的题目与参考答案")
    s.add_argument("--bank", default=str(DEFAULT_BANK), help="题库 JSON 路径（默认 answers.json）")
    s.set_defaults(func=cmd_answers)
    return p


def main(argv=None) -> int:
    # 打包为无控制台程序时 sys.stdout/stderr 为 None：重定向到用户数据目录下的日志文件
    app_paths.setup_stdio("app")
    try:
        if sys.stdout is not None:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    argv = list(sys.argv[1:] if argv is None else argv)
    # 双击打包后的 exe（无任何参数）→ 直接进入一键模式 run（带悬浮控制窗）
    if app_paths.is_frozen() and not argv:
        argv = ["run"]
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "cmd", None):
        parser.print_help()
        print("\n[提示] 上面是总帮助。请在命令后加上子命令，例如:")
        print("  python chaoxing_homework.py detect")
        print("  python chaoxing_homework.py fill --dry-run")
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
