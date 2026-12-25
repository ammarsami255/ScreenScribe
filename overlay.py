"""
Always-on-top, click-through, non-activating visual indicator for ScreenScribe.

Runs Tkinter on the main thread of a lightweight child process (communicating
over stdin JSON lines) so Tcl never hits cross-thread `Tcl_AsyncDelete` errors
and never contends with FastAPI/OpenCV.

Shows:
1. A glowing 4-edge screen border while the agent is actively controlling the PC.
2. A compact floating status pill (bottom-right above taskbar) with pulsing dot,
   step counter, live elapsed timer, and current action label.

Uses Win32 `SW_SHOWNOACTIVATE` and `WS_EX_TRANSPARENT` so the overlay never
steals focus, passes clicks through, and remains visible in recorded videos.
"""

import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
from ctypes import wintypes

STATE_COLORS = {
    "running": ("#22c55e", "#15803d"),   # bright green / dim green pulse
    "stopping": ("#f59e0b", "#b45309"),  # amber pulse
    "done": ("#3b82f6", "#3b82f6"),      # solid blue
    "stopped": ("#94a3b8", "#94a3b8"),   # slate
    "error": ("#ef4444", "#ef4444"),     # solid red
}

BORDER_THICKNESS = 4


class StatusOverlay:
    """Controller used by main.py to drive the overlay subprocess."""

    def __init__(self):
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    def _send(self, payload: dict):
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or proc.stdin is None:
                return
            try:
                proc.stdin.write(json.dumps(payload) + "\n")
                proc.stdin.flush()
            except Exception:
                self._proc = None

    def start(self, max_steps: int = 15):
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                proc = self._proc
                if proc.stdin is not None:
                    try:
                        proc.stdin.write(json.dumps({"cmd": "reset", "max_steps": max_steps}) + "\n")
                        proc.stdin.flush()
                        return
                    except Exception:
                        pass

            creationflags = 0
            if os.name == "nt":
                creationflags = subprocess.CREATE_NO_WINDOW

            self._proc = subprocess.Popen(
                [sys.executable, os.path.abspath(__file__), "--worker", str(max_steps)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                creationflags=creationflags,
            )

    def update(self, step: int | None = None, action: str | None = None, state: str | None = None):
        self._send({"cmd": "update", "step": step, "action": action, "state": state})

    def finish(self, status: str = "done", message: str = ""):
        self._send({"cmd": "finish", "status": status, "message": message})

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def wait(self, timeout: float = 4.0):
        with self._lock:
            proc = self._proc
        if proc is not None:
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()


# ============================================
# WORKER PROCESS (Tkinter on its main thread)
# ============================================

def _run_worker(max_steps: int):
    import tkinter as tk

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetProcessDPIAware()

    GWL_EXSTYLE = -20
    WS_EX_LAYERED = 0x00080000
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_TOPMOST = 0x00000008
    WS_EX_NOACTIVATE = 0x08000000

    HWND_TOPMOST = -1
    SW_SHOWNOACTIVATE = 4
    SWP_NOMOVE = 0x0002
    SWP_NOSIZE = 0x0001
    SWP_NOACTIVATE = 0x0010
    SWP_FRAMECHANGED = 0x0020

    GA_ROOT = 2

    if ctypes.sizeof(ctypes.c_void_p) == 8:
        get_window_long = user32.GetWindowLongPtrW
        set_window_long = user32.SetWindowLongPtrW
        get_window_long.restype = ctypes.c_ssize_t
        set_window_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    else:
        get_window_long = user32.GetWindowLongW
        set_window_long = user32.SetWindowLongW
        get_window_long.restype = ctypes.c_long
        set_window_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]

    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]

    def configure_and_show(win: tk.Misc, show: bool = True):
        win.update_idletasks()
        hwnd = user32.GetAncestor(win.winfo_id(), GA_ROOT)
        if not hwnd:
            return
        ex_style = get_window_long(hwnd, GWL_EXSTYLE)
        new_style = (
            ex_style
            | WS_EX_LAYERED
            | WS_EX_TRANSPARENT
            | WS_EX_TOOLWINDOW
            | WS_EX_TOPMOST
            | WS_EX_NOACTIVATE
        )
        set_window_long(hwnd, GWL_EXSTYLE, new_style)
        user32.SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        if show:
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)

    cmd_q: queue.Queue = queue.Queue()

    def stdin_reader():
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                cmd_q.put(json.loads(line))
            except Exception:
                continue
        cmd_q.put({"cmd": "eof"})

    threading.Thread(target=stdin_reader, daemon=True).start()

    prev_fg = user32.GetForegroundWindow()

    root = tk.Tk()
    root.withdraw()
    configure_and_show(root, show=False)

    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()

    state = {
        "mode": "running",
        "step": 0,
        "max_steps": max_steps,
        "action": "Starting...",
        "start_ts": time.time(),
        "pulse": False,
        "dots": 0,
        "closing": False,
    }

    # --- 4-edge glowing border ---
    edges = []
    edge_geoms = [
        f"{sw}x{BORDER_THICKNESS}+0+0",
        f"{sw}x{BORDER_THICKNESS}+0+{sh - BORDER_THICKNESS}",
        f"{BORDER_THICKNESS}x{sh}+0+0",
        f"{BORDER_THICKNESS}x{sh}+{sw - BORDER_THICKNESS}+0",
    ]
    for geom in edge_geoms:
        win = tk.Toplevel(root)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-alpha", 0.85)
        win.configure(bg=STATE_COLORS["running"][0])
        win.geometry(geom)
        edges.append(win)

    # --- Compact floating status pill (bottom-right above taskbar) ---
    pill_w, pill_h = 340, 58
    pill_x = max(12, sw - pill_w - 20)
    pill_y = max(12, sh - pill_h - 62)

    pill = tk.Toplevel(root)
    pill.withdraw()
    pill.overrideredirect(True)
    pill.attributes("-alpha", 0.94)
    pill.configure(bg=STATE_COLORS["running"][0])
    pill.geometry(f"{pill_w}x{pill_h}+{pill_x}+{pill_y}")

    inner = tk.Frame(pill, bg="#111827")
    inner.place(x=2, y=2, width=pill_w - 4, height=pill_h - 4)

    dot_canvas = tk.Canvas(inner, width=16, height=16, bg="#111827", highlightthickness=0)
    dot_canvas.place(x=12, y=10)
    dot_id = dot_canvas.create_oval(2, 2, 14, 14, fill=STATE_COLORS["running"][0], outline="")

    title_lbl = tk.Label(
        inner,
        text=f"ScreenScribe · Step 0/{max_steps}",
        fg="#f3f4f6",
        bg="#111827",
        font=("Segoe UI", 9, "bold"),
        anchor="w",
    )
    title_lbl.place(x=34, y=7, width=230, height=20)

    timer_lbl = tk.Label(
        inner,
        text="00:00",
        fg="#9ca3af",
        bg="#111827",
        font=("Consolas", 9),
        anchor="e",
    )
    timer_lbl.place(x=266, y=7, width=58, height=20)

    action_lbl = tk.Label(
        inner,
        text="Starting...",
        fg="#cbd5e1",
        bg="#111827",
        font=("Segoe UI", 8),
        anchor="w",
    )
    action_lbl.place(x=14, y=30, width=310, height=18)

    for w in [pill] + edges:
        configure_and_show(w)
    if prev_fg and user32.GetForegroundWindow() != prev_fg:
        user32.SetForegroundWindow(prev_fg)

    def tick():
        try:
            while True:
                msg = cmd_q.get_nowait()
                cmd = msg.get("cmd")
                if cmd == "eof":
                    root.destroy()
                    return
                if cmd == "reset":
                    state["mode"] = "running"
                    state["step"] = 0
                    state["max_steps"] = msg.get("max_steps", max_steps)
                    state["action"] = "Starting..."
                    state["start_ts"] = time.time()
                    state["closing"] = False
                elif cmd == "update":
                    if msg.get("step") is not None:
                        state["step"] = msg["step"]
                    if msg.get("action") is not None:
                        state["action"] = msg["action"]
                    if msg.get("state") is not None:
                        state["mode"] = msg["state"]
                elif cmd == "finish":
                    status = msg.get("status", "done")
                    state["mode"] = status if status in STATE_COLORS else "done"
                    defaults = {
                        "done": "Task Complete!",
                        "stopped": "Stopped by user",
                        "error": "Task encountered an error",
                    }
                    state["action"] = msg.get("message") or defaults.get(state["mode"], status)
                    state["closing"] = True
                    root.after(1800, root.destroy)
        except queue.Empty:
            pass

        bright, dim = STATE_COLORS.get(state["mode"], STATE_COLORS["running"])
        if state["mode"] in ("running", "stopping"):
            state["pulse"] = not state["pulse"]
            state["dots"] = (state["dots"] + 1) % 4
            color = bright if state["pulse"] else dim
        else:
            color = bright

        dot_canvas.itemconfig(dot_id, fill=color)
        pill.configure(bg=color)
        for edge in edges:
            edge.configure(bg=color)

        if not state["closing"]:
            elapsed = int(time.time() - state["start_ts"])
            mm, ss = divmod(elapsed, 60)
            timer_lbl.config(text=f"{mm:02d}:{ss:02d}")

        title_prefix = {
            "running": "ScreenScribe",
            "stopping": "Stopping",
            "done": "Done",
            "stopped": "Stopped",
            "error": "Error",
        }.get(state["mode"], "ScreenScribe")
        title_lbl.config(text=f"{title_prefix} · Step {state['step']}/{state['max_steps']}")

        text = state["action"]
        if text == "Thinking..." and state["mode"] == "running":
            text = "Thinking" + "." * state["dots"]
        if len(text) > 54:
            text = text[:51] + "..."
        action_lbl.config(text=text)

        root.after(450, tick)

    root.after(50, tick)
    root.mainloop()


if __name__ == "__main__" and len(sys.argv) >= 2 and sys.argv[1] == "--worker":
    _max_steps = int(sys.argv[2]) if len(sys.argv) >= 3 else 15
    _run_worker(_max_steps)
