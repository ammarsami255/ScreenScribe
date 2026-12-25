import base64
import ctypes
import io
import json
import os
from ctypes import wintypes

# Keep OpenBLAS from spawning excessive threads / failing on low commit memory
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

import re
import threading
import time
import urllib.request
from typing import Literal

import pyautogui
import pyperclip
import uvicorn
from fastapi import FastAPI, HTTPException, Body
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from openai import OpenAI
from PIL import Image, ImageChops, ImageStat
from pydantic import BaseModel, ConfigDict, Field

from recorder import ScreenRecorder
from overlay import StatusOverlay

# ============================================
# PATHS & SETUP
# ============================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
RECORDINGS_DIR = os.path.join(BASE_DIR, "recordings")
DEBUG_SCREENSHOTS_DIR = os.path.join(BASE_DIR, "debug_screenshots")

# Fix Windows DPI Scaling to prevent PyAutoGUI from overshooting
ctypes.windll.user32.SetProcessDPIAware()

# Global recorder & always-on-top status overlay
recorder = ScreenRecorder(fps=15.0)
overlay = StatusOverlay()

# ============================================
# CONFIG
# ============================================

# Local llama-server OpenAI-compatible endpoint (started by serve_qwen.bat)
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://127.0.0.1:8005/v1").rstrip("/")
LLM_HEALTH_URL = os.getenv(
    "LLM_HEALTH_URL",
    LLM_BASE_URL[:-3] + "/health" if LLM_BASE_URL.endswith("/v1") else LLM_BASE_URL + "/health",
)
LLM_API_KEY = os.getenv("LLM_API_KEY", "local")
AGENT_MODEL = os.getenv("AGENT_MODEL", os.getenv("BRAIN_MODEL", "Qwen3.5-9b"))

# Disable Qwen3.5 thinking mode by default for lower latency and compact context usage
ENABLE_THINKING = os.getenv("ENABLE_THINKING", "0") == "1"

# Resize screenshots to 1280px wide JPEG (~1150-1250 vision tokens vs ~2115 for 1080p PNG)
SCREENSHOT_MAX_WIDTH = int(os.getenv("SCREENSHOT_MAX_WIDTH", "1280"))
SCREENSHOT_JPEG_QUALITY = int(os.getenv("SCREENSHOT_JPEG_QUALITY", "85"))

MAX_STEPS = 15
HISTORY_WINDOW = 10
STEP_PAUSE = 0.6        # Short UI settle time (LLM inference itself takes ~3-5s)
NAV_WAIT = 2.0          # Wait after launching apps or submitting navigation/Enter
MOUSE_MOVE_TIME = 0.2   # Smooth mouse move duration
NO_CHANGE_THRESHOLD = 1.5  # Mean pixel delta (0-255) below which screen looks unchanged

# fail-safe: set True to abort by moving mouse to top-left corner
pyautogui.FAILSAFE = False

# ============================================
# WIN32 SENDINPUT (Reliable hotkeys + Unicode typing)
# ============================================

user32 = ctypes.WinDLL("user32", use_last_error=True)

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MAPVK_VK_TO_VSC = 0


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


KEY_ALIASES = {
    "control": "ctrl",
    "lctrl": "ctrl",
    "windows": "win",
    "lwin": "win",
    "super": "win",
    "meta": "win",
    "lalt": "alt",
    "lshift": "shift",
    "return": "enter",
    "escape": "esc",
    "del": "delete",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "spacebar": "space",
}

VK_CODES = {
    "ctrl": 0xA2,       # VK_LCONTROL
    "rctrl": 0xA3,      # VK_RCONTROL
    "alt": 0xA4,        # VK_LMENU
    "ralt": 0xA5,       # VK_RMENU
    "shift": 0xA0,      # VK_LSHIFT
    "rshift": 0xA1,     # VK_RSHIFT
    "win": 0x5B,        # VK_LWIN
    "rwin": 0x5C,       # VK_RWIN
    "tab": 0x09,
    "enter": 0x0D,
    "esc": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}
for _ch in "abcdefghijklmnopqrstuvwxyz":
    VK_CODES[_ch] = ord(_ch.upper())
for _d in "0123456789":
    VK_CODES[_d] = ord(_d)
for _fn in range(1, 13):
    VK_CODES[f"f{_fn}"] = 0x6F + _fn

EXTENDED_VKS = {0x5B, 0x5C, 0xA3, 0xA5, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E}


def get_foreground_window_title() -> str:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _send_inputs(inputs: list[INPUT]) -> int:
    arr = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        err = ctypes.get_last_error()
        print(f"Warning: SendInput sent {sent}/{len(inputs)} events (win32 error={err})")
    return sent


def _vk_event(vk: int, key_up: bool = False) -> INPUT:
    scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
    flags = KEYEVENTF_KEYUP if key_up else 0
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    return INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)),
    )


def _unicode_events(char: str) -> list[INPUT]:
    code = ord(char)
    down = INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)),
    )
    up = INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(
            ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        ),
    )
    return [down, up]


def send_hotkey_win32(keys: list[str]) -> bool:
    """Press a key or chord via Win32 SendInput with real scan codes and hold delay."""
    norm = normalize_keys(keys)
    if not norm:
        return False

    vks = []
    for k in norm:
        vk = VK_CODES.get(k)
        if vk is None:
            print(f"Fallback to pyautogui for unmapped key: {k!r}")
            if len(norm) == 1:
                pyautogui.press(norm[0])
            else:
                pyautogui.hotkey(*norm, interval=0.04)
            return True
        vks.append(vk)

    for vk in vks:
        _send_inputs([_vk_event(vk, key_up=False)])
        time.sleep(0.03)
    time.sleep(0.04)
    for vk in reversed(vks):
        _send_inputs([_vk_event(vk, key_up=True)])
        time.sleep(0.02)
    return True


def send_unicode_text(text: str):
    """Type arbitrary Unicode/ASCII text directly via SendInput KEYEVENTF_UNICODE."""
    if not text:
        return
    events: list[INPUT] = []
    for ch in text:
        if ch == "\n":
            events.append(_vk_event(VK_CODES["enter"], key_up=False))
            events.append(_vk_event(VK_CODES["enter"], key_up=True))
        else:
            events.extend(_unicode_events(ch))
    sent = _send_inputs(events)
    if sent != len(events):
        # Fallback to clipboard paste if SendInput was partially rejected
        pyperclip.copy(text)
        time.sleep(0.08)
        send_hotkey_win32(["ctrl", "v"])
    time.sleep(0.15)


# ============================================
# CLIENTS & RUNTIME STATE
# ============================================

client = OpenAI(
    base_url=LLM_BASE_URL,
    api_key=LLM_API_KEY,
)

state_lock = threading.Lock()
stop_event = threading.Event()
worker_thread: threading.Thread | None = None

agent_state = {
    "status": "idle",       # idle | running | stopping | done | stopped | error
    "prompt": "",
    "step": 0,
    "max_steps": MAX_STEPS,
    "last_action": "",
    "history": [],
    "error": None,
    "started_at": None,
    "finished_at": None,
}


def update_state(**kwargs):
    with state_lock:
        agent_state.update(kwargs)


def snapshot_state():
    with state_lock:
        data = dict(agent_state)
        data["history"] = list(agent_state["history"])
    return data


def check_llm_health(timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(LLM_HEALTH_URL, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


# ============================================
# SCHEMA (Single-call Brain + Vision JSON)
# ============================================

# Flat primitive schema (no unions/nulls) for fast, reliable grammar-constrained
# decoding in llama-server. `reason` comes first to anchor target selection
# before emitting `action` and normalized `x`/`y`.
class AgentAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(description="Short 3-6 word summary")
    action: Literal["click", "double_click", "type", "hotkey", "press", "wait", "done"]
    x: int = Field(description="Normalized X (0-1000) for click/double_click, else 0")
    y: int = Field(description="Normalized Y (0-1000) for click/double_click, else 0")
    text: str = Field(description="Text to type when action is 'type', else empty string")
    press_enter: bool = Field(description="True to press Enter immediately after typing")
    keys: list[str] = Field(description="Key names for hotkey/press, e.g. ['ctrl','t'], else []")


ACTION_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "agent_action",
        "schema": AgentAction.model_json_schema(),
        "strict": True,
    },
}

SYSTEM_PROMPT = """You are a fast, precise Windows GUI automation agent.
Inspect the screenshot and step history, then return EXACTLY ONE JSON action.

CRITICAL RULES:
1. IGNORE the ScreenScribe page (localhost:8008), the thin colored screen border, and the small ScreenScribe status pill in the bottom-right corner. Never click "Run Task", "Stop", or the status pill.
2. NEVER use alt+tab to find a browser tab! To open a new tab in the active Chrome window, CLICK the '+' button on the tab bar OR use hotkey ["ctrl", "t"].
3. Go straight to known URLs instead of searching Google for them. Example: in a new tab (or after clicking the address bar / hotkey ["ctrl", "l"]), use action="type", text="https://www.youtube.com", press_enter=true.
4. Always combine typing and submitting in ONE step: set press_enter=true for URLs, searches, and Start menu launches.
5. For action="click" or "double_click", give normalized coordinates 0-1000 (top-left=0,0; bottom-right=1000,1000) at the center of the target element.
6. If a previous hotkey/action did NOT change the screen, DO NOT retry it — CLICK the UI element directly (e.g. click '+' for new tab, or click the address bar).
7. Avoid action="wait" when the target button, tab, or search bar is already visible.
8. Only return action="done" when you visually confirm ALL parts of the user's task are completed on screen.
9. Keep "reason" ultra-short (3-6 words)."""


# ============================================
# HELPERS
# ============================================

def strip_thinking(text: str) -> str:
    """Strip any <think>...</think> blocks from reasoning model output."""
    if not text:
        return ""
    if "</think>" in text:
        return text.split("</think>")[-1].strip()
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def normalize_keys(keys: list[str]) -> list[str]:
    out = []
    for k in keys:
        name = k.strip().lower()
        if not name:
            continue
        out.append(KEY_ALIASES.get(name, name))
    return out


def to_screen_pixels(raw_x: float, raw_y: float) -> tuple[int, int]:
    """Convert normalized [0-1000] coordinates to clamped physical screen pixels."""
    sw, sh = pyautogui.size()
    if 0 <= raw_x <= 1000 and 0 <= raw_y <= 1000:
        x = int((raw_x / 1000.0) * sw)
        y = int((raw_y / 1000.0) * sh)
    else:
        x = int(raw_x)
        y = int(raw_y)
    return max(0, min(sw - 1, x)), max(0, min(sh - 1, y))


def format_action(act: AgentAction) -> str:
    """Short human-readable label for logs, history, and UI."""
    if act.action in ("click", "double_click"):
        return f"[{act.action} ({act.x},{act.y})] {act.reason}"
    if act.action == "type":
        suffix = " + enter" if act.press_enter else ""
        return f'[type "{act.text}"{suffix}] {act.reason}'
    if act.action in ("hotkey", "press"):
        combo = "+".join(normalize_keys(act.keys))
        return f"[{act.action} {combo}] {act.reason}"
    return f"[{act.action}] {act.reason}"


def action_signature(act: AgentAction) -> tuple:
    """Signature for detecting stuck/repeated actions."""
    if act.action in ("click", "double_click"):
        return (act.action, act.x // 25, act.y // 25)
    if act.action == "type":
        return (act.action, act.text.strip().lower(), act.press_enter)
    if act.action in ("hotkey", "press"):
        return (act.action, tuple(normalize_keys(act.keys)))
    return (act.action,)


def compute_screen_diff(prev_img: Image.Image | None, curr_img: Image.Image) -> float:
    """Return mean pixel difference (0-255) on a grayscale thumbnail, excluding the overlay border & bottom pill."""
    if prev_img is None:
        return 255.0
    a = prev_img.convert("L").resize((160, 90)).crop((2, 2, 158, 80))
    b = curr_img.convert("L").resize((160, 90)).crop((2, 2, 158, 80))
    diff = ImageChops.difference(a, b)
    return float(ImageStat.Stat(diff).mean[0])


def take_screenshot(step: int) -> tuple[Image.Image, str]:
    """
    Capture the primary monitor, downscale to SCREENSHOT_MAX_WIDTH while preserving
    aspect ratio, save a debug JPEG, and return (PIL.Image, Base64).
    """
    screenshot = pyautogui.screenshot().convert("RGB")
    if screenshot.width > SCREENSHOT_MAX_WIDTH:
        new_h = round(screenshot.height * (SCREENSHOT_MAX_WIDTH / screenshot.width))
        screenshot = screenshot.resize((SCREENSHOT_MAX_WIDTH, new_h), Image.Resampling.LANCZOS)

    os.makedirs(DEBUG_SCREENSHOTS_DIR, exist_ok=True)
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    filename = os.path.join(DEBUG_SCREENSHOTS_DIR, f"debug_step_{step}_{timestamp}.jpg")
    screenshot.save(filename, format="JPEG", quality=SCREENSHOT_JPEG_QUALITY)

    buffered = io.BytesIO()
    screenshot.save(buffered, format="JPEG", quality=SCREENSHOT_JPEG_QUALITY)
    return screenshot, base64.b64encode(buffered.getvalue()).decode()


def decide_next_action(
    task: str,
    history: list[str],
    img_b64: str,
    feedback: str = "",
    temperature: float = 0.0,
) -> AgentAction:
    """Single multimodal call that decides the next action AND click coordinates."""
    recent_history = history[-HISTORY_WINDOW:]
    start_idx = len(history) - len(recent_history) + 1
    history_text = "\n".join(
        f"{start_idx + i}. {h}" for i, h in enumerate(recent_history)
    ) if recent_history else "None yet"

    feedback_block = f"\n{feedback}\n" if feedback else ""

    response = client.chat.completions.create(
        model=AGENT_MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"TASK:\n{task}\n\n"
                            f"Completed steps:\n{history_text}\n"
                            f"{feedback_block}\n"
                            "Look at the screenshot and choose the single next action."
                        ),
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"},
                    },
                ],
            },
        ],
        temperature=temperature,
        max_tokens=512 if ENABLE_THINKING else 120,
        response_format=ACTION_SCHEMA,
        extra_body={"chat_template_kwargs": {"enable_thinking": ENABLE_THINKING}},
    )

    raw = strip_thinking(response.choices[0].message.content or "")
    data = json.loads(raw)
    return AgentAction.model_validate(data)


def wait_with_abort(seconds: float, abort_event: threading.Event | None) -> bool:
    """Sleep for `seconds`, returning True if aborted early."""
    if abort_event is not None:
        return abort_event.wait(seconds)
    time.sleep(seconds)
    return False


def execute_action(act: AgentAction, abort_event: threading.Event | None = None) -> bool:
    """Execute one structured AgentAction. Returns True if aborted during wait."""
    fg = get_foreground_window_title()
    if fg:
        print(f"Foreground: {fg}")

    if act.action == "done":
        return False

    if act.action == "wait":
        return wait_with_abort(NAV_WAIT, abort_event)

    if act.action == "hotkey":
        keys = normalize_keys(act.keys)
        if not keys:
            print("Warning: hotkey with empty keys")
            return False
        send_hotkey_win32(keys)
        delay = NAV_WAIT if ("win" in keys or ("alt" in keys and "tab" in keys) or "enter" in keys) else STEP_PAUSE
        return wait_with_abort(delay, abort_event)

    if act.action == "press":
        keys = normalize_keys(act.keys)
        if not keys:
            print("Warning: press with empty keys")
            return False
        for k in keys:
            send_hotkey_win32([k])
        delay = NAV_WAIT if any(k in ("enter", "win") for k in keys) else STEP_PAUSE
        return wait_with_abort(delay, abort_event)

    if act.action == "type":
        if act.text:
            send_unicode_text(act.text)
        if act.press_enter:
            send_hotkey_win32(["enter"])
            return wait_with_abort(NAV_WAIT, abort_event)
        return wait_with_abort(STEP_PAUSE, abort_event)

    if act.action in ("click", "double_click"):
        x, y = to_screen_pixels(act.x, act.y)
        print(f"Target = ({x}, {y}) [norm ({act.x}, {act.y})]")
        pyautogui.moveTo(x, y, duration=MOUSE_MOVE_TIME)
        time.sleep(0.08)
        if act.action == "double_click":
            pyautogui.doubleClick(x, y)
            return wait_with_abort(NAV_WAIT, abort_event)
        pyautogui.click(x, y)
        return wait_with_abort(STEP_PAUSE, abort_event)

    return False


# ============================================
# MAIN LOOP
# ============================================

def run_task(task: str, abort_event: threading.Event | None = None) -> str:
    """
    Main controller loop:
    Screenshot (720p JPEG) -> Single Qwen3.5-9b JSON call -> Execute (Win32 SendInput) -> Repeat.
    """
    history: list[str] = []
    signatures: list[tuple] = []
    prev_img: Image.Image | None = None

    for step in range(MAX_STEPS):
        if abort_event and abort_event.is_set():
            print("\nTask stopped by user.")
            recorder.set_action_text("Stopped by user")
            return "stopped"

        t0 = time.time()
        update_state(step=step + 1)
        overlay.update(step=step + 1, action="Thinking...", state="running")

        curr_img, img_b64 = take_screenshot(step)
        if abort_event and abort_event.is_set():
            return "stopped"

        feedback_parts = []
        temperature = 0.0

        # Detect if the last action produced no visible change on screen
        diff = compute_screen_diff(prev_img, curr_img)
        if prev_img is not None and diff < NO_CHANGE_THRESHOLD:
            last_label = history[-1] if history else "previous action"
            feedback_parts.append(
                f"CRITICAL: Your last action ({last_label}) caused NO visible screen change (diff={diff:.2f}). "
                "Do NOT repeat it — CLICK the target UI element directly instead (e.g. '+' new tab button or address bar)."
            )
            temperature = 0.25

        # Detect repeated actions or alt+tab oscillation in recent history
        recent_sigs = signatures[-4:]
        alt_tab_count = sum(1 for s in recent_sigs if s == ("hotkey", ("alt", "tab")))
        if alt_tab_count >= 1:
            feedback_parts.append(
                "CRITICAL: Do NOT use alt+tab — it toggles between windows and loses your place. "
                "Click the Chrome tab, '+' button, or address bar directly instead."
            )
        if len(signatures) >= 2 and signatures[-1] == signatures[-2]:
            feedback_parts.append(
                "WARNING: You repeated the same action twice. Choose a completely DIFFERENT action."
            )
            temperature = 0.3

        act = decide_next_action(
            task,
            history,
            img_b64,
            feedback="\n".join(feedback_parts),
            temperature=temperature,
        )
        dt = time.time() - t0

        label = format_action(act)
        print(f"STEP {step + 1}/{MAX_STEPS} ({dt:.2f}s, diff={diff:.1f}) -> {label}")
        recorder.set_action_text(act.reason or act.action)
        overlay.update(step=step + 1, action=act.reason or act.action, state="running")
        update_state(last_action=label)

        if act.action == "done":
            print("\nCOMPLETE")
            recorder.set_action_text("Task Complete!")
            wait_with_abort(1.0, abort_event)
            return "done"

        if abort_event and abort_event.is_set():
            return "stopped"

        aborted = execute_action(act, abort_event)

        prev_img = curr_img
        history.append(label)
        signatures.append(action_signature(act))
        update_state(history=list(history))

        if aborted:
            return "stopped"

    return "done"


# ============================================
# FASTAPI APP
# ============================================

def create_app() -> FastAPI:
    app = FastAPI(title="ScreenScribe")

    os.makedirs(STATIC_DIR, exist_ok=True)
    os.makedirs(RECORDINGS_DIR, exist_ok=True)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.mount("/recordings", StaticFiles(directory=RECORDINGS_DIR), name="recordings")

    def background_task_runner(prompt: str):
        stop_event.clear()
        update_state(
            status="running",
            prompt=prompt,
            step=0,
            max_steps=MAX_STEPS,
            last_action="",
            history=[],
            error=None,
            started_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            finished_at=None,
        )
        recorder.start_recording(task_name="Qwen_Task")
        overlay.start(max_steps=MAX_STEPS)
        final_status = "done"
        err_msg = None
        try:
            final_status = run_task(prompt, abort_event=stop_event)
        except Exception as e:
            final_status = "error"
            err_msg = str(e)
            print(f"Task encountered an error: {e}")
        finally:
            recorder.stop_recording()
            overlay.finish(status=final_status, message=err_msg or "")
            update_state(
                status=final_status,
                error=err_msg,
                finished_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            )

    @app.post("/api/run")
    def api_run_task(prompt: str = Body(..., embed=True)):
        global worker_thread
        clean_prompt = prompt.strip()
        if not clean_prompt:
            raise HTTPException(status_code=400, detail="Prompt cannot be empty.")

        if worker_thread is not None and worker_thread.is_alive():
            raise HTTPException(status_code=409, detail="A task is already running.")

        if not check_llm_health():
            raise HTTPException(
                status_code=503,
                detail=f"Qwen server is not reachable at {LLM_HEALTH_URL}. Start serve_qwen.bat first.",
            )

        worker_thread = threading.Thread(
            target=background_task_runner,
            args=(clean_prompt,),
            daemon=True,
        )
        worker_thread.start()
        return {"status": "started", "prompt": clean_prompt}

    @app.post("/api/stop")
    def api_stop_task():
        if worker_thread is None or not worker_thread.is_alive():
            return {"status": "idle"}
        stop_event.set()
        update_state(status="stopping")
        overlay.update(action="Stopping...", state="stopping")
        return {"status": "stopping"}

    @app.get("/api/status")
    def api_status():
        state = snapshot_state()
        state["llm_online"] = check_llm_health()
        state["llm_url"] = LLM_BASE_URL
        state["model"] = AGENT_MODEL
        return state

    @app.get("/api/recordings")
    def api_recordings():
        items = []
        if os.path.isdir(RECORDINGS_DIR):
            for name in os.listdir(RECORDINGS_DIR):
                if not name.lower().endswith(".mp4"):
                    continue
                path = os.path.join(RECORDINGS_DIR, name)
                if not os.path.isfile(path):
                    continue
                stat = os.stat(path)
                items.append({
                    "name": name,
                    "size_bytes": stat.st_size,
                    "modified": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)),
                    "mtime": stat.st_mtime,
                    "url": f"/recordings/{name}",
                })
        items.sort(key=lambda x: x["mtime"], reverse=True)
        for item in items:
            item.pop("mtime", None)
        return {"recordings": items}

    @app.get("/")
    def serve_frontend():
        index_path = os.path.join(STATIC_DIR, "index.html")
        with open(index_path, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())

    return app


app = create_app()

if __name__ == "__main__":
    print("Starting ScreenScribe FastAPI Server on http://localhost:8008")
    uvicorn.run(app, host="0.0.0.0", port=8008)
