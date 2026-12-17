#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
学习通作业助手 —— 悬浮控制窗  control_panel.py
================================================
在浏览器界面上方显示一个置顶小窗，让使用者随时看到进度并控制脚本：

  - 实时显示：当前正在处理哪份作业、第几题 / 共几题、答案来源（题库 / 智能搜题）
  - 三个按钮：暂停、开始/继续、停止
  - 进度条 + 计数（0/17 → 17/17）
  - 标题栏可拖动；脚本需要点击的位置若被小窗挡住，小窗会自动临时隐藏
  - 使用 WS_EX_NOACTIVATE：点击小窗按钮不会抢走浏览器输入焦点（不影响正在键入的答案）

依赖：Python 标准库 tkinter（Windows 版 Python 自带，无需额外安装）。
创建时间: 2026-12-17
"""
from __future__ import annotations

import ctypes
import queue
import sys
import threading
import time

try:
    import tkinter as tk
    _HAS_TK = True
except Exception:  # pragma: no cover
    tk = None
    _HAS_TK = False

IS_WINDOWS = sys.platform == "win32"
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TOOLWINDOW = 0x00000080
_GWL_EXSTYLE = -20

if IS_WINDOWS:
    _user32 = ctypes.windll.user32
    try:
        _user32.GetParent.restype = ctypes.c_void_p
        _user32.GetParent.argtypes = [ctypes.c_void_p]
        _user32.GetWindowLongW.restype = ctypes.c_long
        _user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        _user32.SetWindowLongW.restype = ctypes.c_long
        _user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
    except Exception:  # pragma: no cover
        pass
else:
    _user32 = None


class TaskStopped(Exception):
    """用户点击「停止」后在检查点抛出，用于中断整个任务。"""


class TaskControl:
    """工作线程 ↔ 界面线程之间的控制器（线程安全）。

    工作线程调用 check() 响应暂停/停止，调用 set_headline()/set_step()/set_progress()
    更新进度；界面线程通过 drain_messages() 读取消息、run_ui_cmds() 执行界面指令。
    """

    def __init__(self):
        self._resume = threading.Event()
        self._resume.set()           # set = 运行中；clear = 已暂停
        self._stop = threading.Event()
        self._msgs = queue.Queue()
        self._ui_cmds = queue.Queue()
        self._finished = False
        self._finish_level = ""
        self.panel = None

    # ---------------- 工作线程调用 ----------------
    def check(self) -> None:
        """检查点：已停止则抛 TaskStopped；已暂停则阻塞到「继续」或「停止」。"""
        if self._stop.is_set():
            raise TaskStopped()
        if not self._resume.is_set():
            self._msgs.put(("paused", True))
            while not self._resume.wait(0.1):
                if self._stop.is_set():
                    raise TaskStopped()
            if self._stop.is_set():
                raise TaskStopped()
            self._msgs.put(("paused", False))

    @property
    def is_paused(self) -> bool:
        return not self._resume.is_set()

    @property
    def is_stopped(self) -> bool:
        return self._stop.is_set()

    @property
    def is_finished(self) -> bool:
        return self._finished

    def pause(self) -> None:
        if not self._finished:
            self._resume.clear()

    def resume(self) -> None:
        if not self._finished:
            self._resume.set()

    def stop(self) -> None:
        self._stop.set()
        self._resume.set()   # 唤醒暂停中的 check()

    def finish(self, ok: bool, headline: str, detail: str = "",
               level: str = "") -> None:
        """任务结束（成功/停止/出错）时调用一次，通知界面显示最终结果。"""
        if self._finished:
            return
        self._finished = True
        self._finish_level = level or ("success" if ok else "error")
        self._resume.set()
        self._msgs.put(("finished", (ok, headline, detail, self._finish_level)))

    def set_headline(self, text: str) -> None:
        self._msgs.put(("headline", text))

    def set_step(self, text: str) -> None:
        self._msgs.put(("step", text))

    def set_progress(self, done: int, total: int) -> None:
        self._msgs.put(("progress", (done, total)))

    # ---------------- 界面线程调用 ----------------
    def drain_messages(self):
        out = []
        while True:
            try:
                out.append(self._msgs.get_nowait())
            except queue.Empty:
                break
        return out

    def run_ui_cmds(self) -> None:
        while True:
            try:
                fn = self._ui_cmds.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass

    def call_ui(self, fn):
        """在工作线程里同步执行 fn 于界面线程（界面线程自己调用时直接执行）。"""
        if threading.current_thread() is threading.main_thread():
            return fn()
        ev = threading.Event()
        box = {}

        def runner():
            try:
                box["r"] = fn()
            except Exception as exc:  # noqa: BLE001
                box["e"] = exc
            finally:
                ev.set()

        self._ui_cmds.put(runner)
        if not ev.wait(2.0):
            return None
        if "e" in box:
            raise box["e"]
        return box.get("r")


class ControlPanel:
    """置顶悬浮小窗（必须在主线程创建并运行 run()）。"""

    WIDTH = 340
    HEIGHT = 192

    BG = "#1f2532"
    HEADER_BG = "#2a3244"
    BORDER = "#3a4560"
    TEXT = "#eef2fa"
    SUB = "#b8c4da"
    ACCENT = "#3b82f6"
    GREEN = "#22c55e"
    AMBER = "#f59e0b"
    RED = "#ef4444"
    TRACK = "#353f54"

    def __init__(self, control: TaskControl, version: str = "",
                 title: str = "学习通作业助手"):
        if not _HAS_TK:
            raise RuntimeError("当前 Python 未安装 tkinter，无法显示悬浮窗")
        self.control = control
        self.control.panel = self
        self.version = version
        self._closed = False
        self._mode = "running"       # running / paused / stopping / done
        self._rect = (0, 0, 0, 0)
        self._done_count = 0
        self._total_count = 0
        self._drag = None
        self._hidden_for_click = False
        self._want_close = False
        self._auto_close_job = None
        self._progress_color = self.ACCENT
        self._base_headline = "正在准备…"

        self.root = tk.Tk()
        self.root.title(title + (" v" + version if version else ""))
        self.root.overrideredirect(True)
        self.root.configure(bg=self.BG)
        try:
            self.root.attributes("-topmost", True)
            self.root.attributes("-alpha", 0.96)
        except Exception:
            pass

        self._build()
        self._place_default()
        self.root.update_idletasks()
        self._remember_rect()
        self._apply_noactivate()
        self._apply_mode()
        try:
            self.root.protocol("WM_DELETE_WINDOW", self._on_close_clicked)
        except Exception:
            pass

    # ---------------- 构建界面 ----------------
    def _font(self, size: int, bold: bool = False):
        return ("Microsoft YaHei UI", size, "bold" if bold else "normal")

    def _build(self) -> None:
        root = self.root

        # 外框（1px 描边）
        outer = tk.Frame(root, bg=self.BORDER)
        outer.pack(fill="both", expand=True)
        self.card = tk.Frame(outer, bg=self.BG)
        self.card.pack(fill="both", expand=True, padx=1, pady=1)

        # 标题栏（可拖动）
        self.header = tk.Frame(self.card, bg=self.HEADER_BG, height=30)
        self.header.pack(fill="x")
        self.header.pack_propagate(False)
        self.title_lbl = tk.Label(
            self.header, text="● 学习通作业助手" + ("  v" + self.version if self.version else ""),
            bg=self.HEADER_BG, fg=self.TEXT, font=self._font(9, True), anchor="w")
        self.title_lbl.pack(side="left", padx=10)
        self.x_lbl = tk.Label(
            self.header, text="×", bg=self.HEADER_BG, fg=self.SUB,
            font=self._font(11, True), cursor="hand2", padx=8)
        self.x_lbl.pack(side="right", padx=2)
        self.x_lbl.bind("<Button-1>", lambda _e: self._on_close_clicked())
        self.x_lbl.bind("<Enter>", lambda _e: self.x_lbl.configure(fg="#ffffff"))
        self.x_lbl.bind("<Leave>", lambda _e: self.x_lbl.configure(fg=self.SUB))
        for w in (self.header, self.title_lbl):
            w.bind("<Button-1>", self._start_drag)
            w.bind("<B1-Motion>", self._on_drag)

        body = tk.Frame(self.card, bg=self.BG)
        body.pack(fill="both", expand=True, padx=12, pady=(8, 10))

        self.headline_lbl = tk.Label(
            body, text="● 正在运行", bg=self.BG, fg=self.ACCENT,
            font=self._font(11, True), anchor="w")
        self.headline_lbl.pack(fill="x")

        self.step_lbl = tk.Label(
            body, text="正在准备…", bg=self.BG, fg=self.SUB,
            font=self._font(9), anchor="w", justify="left",
            wraplength=self.WIDTH - 28, height=2)
        self.step_lbl.pack(fill="x", pady=(3, 4))

        bar_row = tk.Frame(body, bg=self.BG)
        bar_row.pack(fill="x", pady=(0, 8))
        self.bar = tk.Canvas(bar_row, width=self.WIDTH - 90, height=8, bg=self.TRACK,
                             highlightthickness=0, bd=0)
        self.bar.pack(side="left", pady=4)
        self.bar_fill = self.bar.create_rectangle(0, 0, 0, 8, fill=self.ACCENT, width=0)
        self.count_lbl = tk.Label(bar_row, text="0 / 0", bg=self.BG, fg=self.SUB,
                                  font=self._font(8), anchor="e")
        self.count_lbl.pack(side="right")

        btns = tk.Frame(body, bg=self.BG)
        btns.pack(fill="x")
        self.btn_pause = self._make_button(btns, "暂停", self._on_pause, self._btn_style("normal"))
        self.btn_resume = self._make_button(btns, "开始/继续", self._on_resume, self._btn_style("primary"))
        self.btn_stop = self._make_button(btns, "停止", self._on_stop, self._btn_style("danger"))
        for b in (self.btn_pause, self.btn_resume, self.btn_stop):
            b.pack(side="left", expand=True, fill="x", padx=3)

    def _make_button(self, parent, text, command, style):
        bg, fg, active_bg = style
        return tk.Button(
            parent, text=text, command=command, bg=bg, fg=fg,
            activebackground=active_bg, activeforeground="#ffffff",
            disabledforeground="#73809a", relief="flat", bd=0,
            highlightthickness=0, cursor="hand2", font=self._font(9, True),
            padx=6, pady=6, takefocus=0)

    @staticmethod
    def _btn_style(kind: str):
        if kind == "primary":
            return "#2563eb", "#ffffff", "#3b82f6"
        if kind == "danger":
            return "#b91c1c", "#ffffff", "#dc2626"
        return "#334155", "#e2e8f0", "#475569"

    def _place_default(self) -> None:
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, sw - self.WIDTH - 18)
        y = max(0, sh - self.HEIGHT - 84)   # 留出任务栏高度
        self.root.geometry("%dx%d+%d+%d" % (self.WIDTH, self.HEIGHT, x, y))

    def _apply_noactivate(self) -> None:
        """点击悬浮窗不抢焦点：避免中断正在键入到学习通编辑器里的文字。"""
        if not IS_WINDOWS or _user32 is None:
            return
        try:
            self.root.update_idletasks()
            hwnd = _user32.GetParent(self.root.winfo_id())
            if not hwnd:
                hwnd = self.root.winfo_id()
            ex = _user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            _user32.SetWindowLongW(hwnd, _GWL_EXSTYLE,
                                   ex | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW)
        except Exception:
            pass

    # ---------------- 拖动 ----------------
    def _start_drag(self, event) -> None:
        try:
            self._drag = (event.x_root - self.root.winfo_rootx(),
                          event.y_root - self.root.winfo_rooty())
        except Exception:
            self._drag = None

    def _on_drag(self, event) -> None:
        if not self._drag:
            return
        dx, dy = self._drag
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(-self.WIDTH + 80, min(event.x_root - dx, sw - 80))
        y = max(0, min(event.y_root - dy, sh - 40))
        self.root.geometry("+%d+%d" % (x, y))
        self._remember_rect()

    def _remember_rect(self) -> None:
        try:
            self._rect = (self.root.winfo_rootx(), self.root.winfo_rooty(),
                          self.root.winfo_width(), self.root.winfo_height())
        except Exception:
            pass

    # ---------------- 点击穿透保护 ----------------
    def contains(self, x: int, y: int) -> bool:
        """(x, y) 是否落在悬浮窗矩形内（工作线程可调用）。"""
        if self._closed:
            return False
        l, t, w, h = self._rect
        return l <= x <= l + w and t <= y <= t + h

    def hide_temporarily(self) -> None:
        """脚本即将点击悬浮窗覆盖的位置时，先临时隐藏小窗。"""
        if self._closed or self._hidden_for_click:
            return
        self._hidden_for_click = True

        def _hide():
            if not self._closed:
                try:
                    self.root.withdraw()
                except Exception:
                    pass

        try:
            self.control.call_ui(_hide)
        except Exception:
            pass
        time.sleep(0.07)

    def restore_after_click(self) -> None:
        if not self._hidden_for_click or self._closed:
            return
        self._hidden_for_click = False

        def _show():
            if self._closed:
                return
            try:
                self.root.deiconify()
                self.root.lift()
                self.root.attributes("-topmost", True)
                self.root.update_idletasks()
                self._remember_rect()
            except Exception:
                pass

        try:
            self.control.call_ui(_show)
        except Exception:
            pass
        time.sleep(0.05)

    # ---------------- 状态/按钮 ----------------
    def _set_mode(self, mode: str) -> None:
        if self._mode in ("done", "stopping") and mode in ("running", "paused"):
            return
        self._mode = mode
        self._apply_mode()

    def _apply_mode(self) -> None:
        mode = self._mode
        if mode == "running":
            self._set_btn(self.btn_pause, "暂停", True)
            self._set_btn(self.btn_resume, "开始/继续", False)
            self._set_btn(self.btn_stop, "停止", True)
            self._set_headline_color(self.ACCENT)
            self._set_headline("● " + self._base_headline)
        elif mode == "paused":
            self._set_btn(self.btn_pause, "暂停", False)
            self._set_btn(self.btn_resume, "开始/继续", True)
            self._set_btn(self.btn_stop, "停止", True)
            self._set_headline_color(self.AMBER)
            self._set_headline("❚❚ 已暂停｜" + self._base_headline)
        elif mode == "stopping":
            self._set_btn(self.btn_pause, "暂停", False)
            self._set_btn(self.btn_resume, "开始/继续", False)
            self._set_btn(self.btn_stop, "停止", False)
            self._set_headline_color(self.AMBER)
            self._set_headline("● 正在停止…")
        else:  # done
            self._set_btn(self.btn_pause, "暂停", False)
            self._set_btn(self.btn_resume, "开始/继续", False)
            self._set_btn(self.btn_stop, "关闭", True)

    @staticmethod
    def _set_btn(btn, text: str, enabled: bool) -> None:
        try:
            btn.configure(text=text, state=("normal" if enabled else "disabled"))
        except Exception:
            pass

    def _set_headline(self, text: str) -> None:
        try:
            self.headline_lbl.configure(text=text)
        except Exception:
            pass

    def _set_headline_color(self, color: str) -> None:
        try:
            self.headline_lbl.configure(fg=color)
        except Exception:
            pass

    def _set_step(self, text: str) -> None:
        try:
            self.step_lbl.configure(text=text)
        except Exception:
            pass

    def _set_progress(self, done: int, total: int) -> None:
        self._done_count, self._total_count = max(0, done), max(0, total)
        try:
            self.count_lbl.configure(text="%d / %d" % (self._done_count, self._total_count))
            self._draw_bar()
        except Exception:
            pass

    def _draw_bar(self) -> None:
        total = self._total_count
        ratio = 1.0 if total <= 0 else max(0.0, min(1.0, self._done_count / float(total)))
        width = max(1, self.bar.winfo_width())
        if width <= 1:
            width = self.WIDTH - 90
        x1 = int(width * ratio)
        self.bar.coords(self.bar_fill, 0, 0, x1, 8)
        try:
            self.bar.itemconfigure(self.bar_fill, fill=self._progress_color)
        except Exception:
            pass

    # ---------------- 按钮事件 ----------------
    def _on_pause(self) -> None:
        if self._mode != "running":
            return
        self.control.pause()
        self._set_mode("paused")

    def _on_resume(self) -> None:
        if self._mode != "paused":
            return
        self.control.resume()
        self._set_mode("running")

    def _on_stop(self) -> None:
        if self._mode == "done":
            self.close()
            return
        if self._mode == "stopping":
            return
        self._mode = "stopping"
        self._apply_mode()
        self._set_step("等待当前动作结束…")
        self.control.stop()

    def _on_close_clicked(self) -> None:
        if self._closed:
            return
        if self._mode in ("done", "stopping"):
            self.close()
            return
        self._want_close = True
        self._on_stop()
        # 兜底：最多等 6 秒，避免极端情况下窗口关不掉
        try:
            self.root.after(6000, self.close)
        except Exception:
            pass

    # ---------------- 消息轮询 ----------------
    def _on_finished(self, ok: bool, headline: str, detail: str, level: str) -> None:
        self._mode = "done"
        color = {"success": self.GREEN, "warn": self.AMBER}.get(level, self.RED)
        self._set_headline_color(color)
        self._set_headline(("● " if ok else "■ ") + headline)
        if detail:
            self._set_step(detail)
        if ok:
            self._progress_color = self.GREEN
            self._set_progress(max(self._total_count, self._done_count), max(self._total_count, self._done_count))
        self._apply_mode()
        if self._want_close:
            self.close()
            return
        if ok:
            try:
                self._auto_close_job = self.root.after(5000, self.close)
            except Exception:
                pass

    def _poll(self) -> None:
        if self._closed:
            return
        self.control.run_ui_cmds()
        for kind, payload in self.control.drain_messages():
            if self._closed:
                return
            if kind == "headline":
                self._base_headline = str(payload)
                if self._mode in ("running", "paused"):
                    self._apply_mode()
            elif kind == "step":
                self._set_step(str(payload))
            elif kind == "progress":
                self._set_progress(int(payload[0]), int(payload[1]))
            elif kind == "paused":
                if payload and self._mode == "running":
                    self._set_mode("paused")
                elif (not payload) and self._mode == "paused":
                    self._set_mode("running")
            elif kind == "finished":
                ok, headline, detail, level = payload
                self._on_finished(bool(ok), str(headline), str(detail or ""), str(level or ""))
        if not self._closed:
            try:
                self.root.after(50, self._poll)
            except Exception:
                pass

    def run(self) -> None:
        """进入界面主循环（阻塞直到窗口关闭）。"""
        self.root.after(50, self._poll)
        self.root.mainloop()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._auto_close_job is not None:
                self.root.after_cancel(self._auto_close_job)
        except Exception:
            pass
        try:
            self.root.quit()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass
