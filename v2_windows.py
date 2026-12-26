# -*- coding: utf-8 -*-
"""Win32 window lookup + capture for the Kindle dashboard v2 screenshot page.

Read-only towards the target applications: we only enumerate windows, ask the
window manager to paint them into an off-screen bitmap (PrintWindow), and never
send input or modify anything.

Capture strategy per window (visible, not minimized, not cloaked):
  1. PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT=2)   -> works even when covered
  2. BitBlt from GetWindowDC(hwnd)                     -> classic fallback
  3. BitBlt from the screen DC at the window rect      -> last resort (visible windows only)
  4. ImageGrab.grab(bbox=window rect)                  -> last resort if BitBlt fails
If every method produces a blank/black frame we report capture_failed and the
renderer shows a placeholder page instead.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import re
import time

import psutil
from PIL import Image, ImageGrab, ImageStat

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    dwmapi = ctypes.WinDLL("dwmapi")
except Exception:
    dwmapi = None

# ---------------------------------------------------------------------------
# DPI awareness: prefer Per-Monitor Aware v2 (Win10 1703+), fall back to v1.
# Must run before any window/coordinate work so GetWindowRect, PrintWindow
# bitmaps, SetCursorPos and SendInput all share the same physical-pixel space.
# ---------------------------------------------------------------------------
DPI_MODE = "not-initialised"


def _init_dpi_awareness() -> str:
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wt.BOOL
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return "per-monitor-v2"
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return "per-monitor-v1"
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
        return "system-aware"
    except Exception:
        return "unknown"


def dpi_awareness_info() -> dict:
    """Report the live DPI awareness of this process (verified via user32)."""
    info = {"mode": DPI_MODE, "per_monitor_v2": False, "per_monitor_v1": False, "awareness": None, "awareness_name": ""}
    try:
        user32.GetThreadDpiAwarenessContext.restype = wt.HANDLE
        ctx = user32.GetThreadDpiAwarenessContext()
        user32.AreDpiAwarenessContextsEqual.argtypes = [wt.HANDLE, ctypes.c_void_p]
        user32.AreDpiAwarenessContextsEqual.restype = wt.BOOL
        user32.GetAwarenessFromDpiAwarenessContext.argtypes = [wt.HANDLE]
        user32.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int
        aware = int(user32.GetAwarenessFromDpiAwarenessContext(ctx))
        info.update({
            "per_monitor_v2": bool(user32.AreDpiAwarenessContextsEqual(ctx, ctypes.c_void_p(-4))),
            "per_monitor_v1": bool(user32.AreDpiAwarenessContextsEqual(ctx, ctypes.c_void_p(-3))),
            "awareness": aware,
            "awareness_name": {0: "unaware", 1: "system-aware", 2: "per-monitor-aware"}.get(aware, str(aware)),
        })
    except Exception as e:
        info["error"] = str(e)[:80]
    try:
        user32.GetDpiForSystem.restype = wt.UINT
        info["system_dpi"] = int(user32.GetDpiForSystem())
    except Exception:
        pass
    return info


DPI_MODE = _init_dpi_awareness()

SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
PW_RENDERFULLCONTENT = 2
DWMWA_CLOAKED = 14
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
DIB_RGB_COLORS = 0

# ---------------------------------------------------------------------------
# ctypes prototypes (64-bit safe)
# ---------------------------------------------------------------------------
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
user32.EnumWindows.restype = wt.BOOL
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL
user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindow.restype = wt.BOOL
user32.IsIconic.argtypes = [wt.HWND]
user32.IsIconic.restype = wt.BOOL
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.ShowWindow.restype = wt.BOOL
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetWindowRect.restype = wt.BOOL
user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wt.LONG
user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
user32.PrintWindow.restype = wt.BOOL
user32.GetWindowDC.argtypes = [wt.HWND]
user32.GetWindowDC.restype = wt.HDC
user32.GetDC.argtypes = [wt.HWND]
user32.GetDC.restype = wt.HDC
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.ReleaseDC.restype = ctypes.c_int

kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CloseHandle.restype = wt.BOOL

gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteObject.restype = wt.BOOL
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.DeleteDC.restype = wt.BOOL
gdi32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
gdi32.GetDIBits.restype = ctypes.c_int
gdi32.BitBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD]
gdi32.BitBlt.restype = wt.BOOL

if dwmapi is not None:
    dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


# ---------------------------------------------------------------------------
# matching rules (verified on Windows 11; see README)
#   Orca       : Orca.exe         / Chrome_WidgetWin_1 / title "Orca"
#   DSH        : "DeepSeek Harness.exe" / Chrome_WidgetWin_1 / title "… — DeepSeek Harness"
#   Antigravity: Antigravity.exe  / Chrome_WidgetWin_1 / title contains "Antigravity"
# ---------------------------------------------------------------------------
RULES = {
    "orca": {
        "label": "Orca",
        "exe": ("orca.exe",),
        "title_re": re.compile(r"^orca(\b|$)", re.I),
    },
    "dsh": {
        "label": "DSH",
        "exe": ("deepseek harness.exe", "deepseek-harness.exe", "deepseekharness.exe"),
        "title_re": re.compile(r"deepseek\s*harness", re.I),
    },
    "antigravity": {
        "label": "Antigravity",
        "exe": ("antigravity.exe", "antigravity ide.exe"),
        "title_re": re.compile(r"antigravity", re.I),
    },
}
AGENT_KEYS = ("orca", "dsh", "antigravity")


class CaptureError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _exe_for_pid(pid: int) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


def _class_of(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _title_of(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _rect_of(hwnd):
    r = wt.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))


def _is_cloaked(hwnd) -> bool:
    if dwmapi is None:
        return False
    v = wt.DWORD(0)
    try:
        hr = dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(v), ctypes.sizeof(v))
        return hr == 0 and v.value != 0
    except Exception:
        return False


def list_windows() -> list[dict]:
    """Enumerate all top-level windows that look like an app main window."""
    out: list[dict] = []
    exe_cache: dict[int, str] = {}

    def _cb(hwnd, _lparam):
        try:
            pid = wt.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            pid = int(pid.value)
            if pid not in exe_cache:
                exe_cache[pid] = _exe_for_pid(pid)
            exe = exe_cache[pid].lower()
            cls = _class_of(hwnd)
            if not cls.startswith("Chrome_WidgetWin_") or cls == "Chrome_WidgetWin_0":
                return True
            title = _title_of(hwnd)
            exstyle = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
            visible = bool(user32.IsWindowVisible(hwnd))
            iconic = bool(user32.IsIconic(hwnd))
            cloaked = _is_cloaked(hwnd)
            rect = _rect_of(hwnd) or (0, 0, 0, 0)
            out.append({
                "hwnd": int(hwnd), "pid": pid, "exe": exe, "class": cls, "title": title,
                "visible": visible, "iconic": iconic, "cloaked": cloaked,
                "tool": bool(exstyle & WS_EX_TOOLWINDOW),
                "rect": rect, "area": max(0, rect[2]) * max(0, rect[3]),
            })
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return out


def _running_exes() -> tuple[set[str], int]:
    """Return (set of lower-case process names, count of agy.exe CLI processes)."""
    names: set[str] = set()
    agy = 0
    try:
        for p in psutil.process_iter(["name"]):
            n = (p.info.get("name") or "").lower()
            if n:
                names.add(n)
                if n == "agy.exe":
                    agy += 1
    except Exception:
        pass
    return names, agy


def find_window(agent: str) -> dict:
    """Locate the best main window for an agent. Never raises for 'not found'."""
    rule = RULES[agent]
    label = rule["label"]
    exes = rule["exe"]
    all_wins = list_windows()
    proc_names, agy_count = _running_exes()
    exe_running = any(e in proc_names for e in exes)

    # Minimised windows report a tiny/negative rect (-32000,-32000,160x28), so
    # keep them as candidates via their iconic flag and only apply the minimum
    # size rule to normal windows.
    cands = [w for w in all_wins if w["exe"] in exes and not w["tool"] and w["title"].strip()
             and (w["iconic"] or (w["rect"][2] >= 200 and w["rect"][3] >= 150))]
    # prefer windows whose title matches the app's title pattern, then bigger area
    cands.sort(key=lambda w: (0 if rule["title_re"].search(w["title"]) else 1, -w["area"]))

    visible_ok = [w for w in cands if w["visible"] and not w["iconic"] and not w["cloaked"]]
    result = {
        "agent": agent, "label": label, "exe_running": exe_running, "cli_processes": agy_count,
        "candidates": [
            {"hwnd": w["hwnd"], "exe": w["exe"], "title": w["title"][:60], "class": w["class"],
             "visible": w["visible"], "iconic": w["iconic"], "cloaked": w["cloaked"],
             "size": [w["rect"][2], w["rect"][3]], "pid": w["pid"]}
            for w in cands
        ],
        "window": None,
        "best_candidate": (cands[0] if cands else None),
        "reason": None,
    }
    if visible_ok:
        w = visible_ok[0]
        result["window"] = w
        return result
    minim = [w for w in cands if w["iconic"] or (w["rect"][0] <= -32000 and w["rect"][1] <= -32000)]
    hidden = [w for w in cands if not w["visible"]]
    if minim:
        result["reason"] = "minimized"
    elif hidden:
        result["reason"] = "hidden"
    elif exe_running:
        result["reason"] = "no_window"
    else:
        result["reason"] = "not_running"
    return result


# ---------------------------------------------------------------------------
# v4: wake / foreground before screenshot
# ---------------------------------------------------------------------------
SW_RESTORE = 9
WAKE_SETTLE_S = 0.25


def wake_window(agent: str) -> dict:
    """Restore (if minimized) and foreground the agent's main window.

    Never raises.  Returns a small dict describing what happened; when the app
    has no window we simply report the reason and the caller captures as usual.
    """
    t0 = time.perf_counter()
    out = {"agent": agent, "attempted": False, "restored": False, "focused": False,
           "was_minimized": False, "was_foreground": False, "action": "", "reason": "",
           "hwnd": None, "title": "", "ms": 0.0}
    try:
        if agent not in RULES:
            out["reason"] = "unknown_agent"
            return out
        res = find_window(agent)
        w = res.get("window") or res.get("best_candidate")
        if not w:
            out["reason"] = res.get("reason") or "not_found"
            return out
        hwnd = int(w["hwnd"])
        out["hwnd"] = hwnd
        out["title"] = (w.get("title") or "")[:80]
        if not user32.IsWindow(hwnd):
            out["reason"] = "window_gone"
            return out
        import v3_click  # lazy import: reuses the v3 foreground helpers (AttachThreadInput / ALT fallback)
        was_fg = bool(v3_click._foreground_is(hwnd))
        iconic = bool(user32.IsIconic(hwnd))
        visible = bool(user32.IsWindowVisible(hwnd))
        out["was_foreground"] = was_fg
        out["was_minimized"] = iconic
        if not visible and not iconic and not was_fg:
            out["reason"] = "hidden"
            return out
        out["attempted"] = True
        actions: list[str] = []
        if iconic:
            user32.ShowWindow(hwnd, SW_RESTORE)
            out["restored"] = True
            actions.append("restore")
            time.sleep(0.05)
        if was_fg and not iconic:
            out["focused"] = True
            out["action"] = "already_foreground"
            return out
        ok = bool(v3_click._bring_to_front(hwnd))
        out["focused"] = ok
        if ok:
            actions.append("foreground")
            time.sleep(WAKE_SETTLE_S)
        else:
            out["reason"] = "foreground_failed"
            if out["restored"]:
                time.sleep(WAKE_SETTLE_S)
        out["action"] = "+".join(actions) or "noop"
    except Exception as e:
        out["reason"] = f"{type(e).__name__}: {str(e)[:60]}"
    finally:
        out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


# ---------------------------------------------------------------------------
# raw capture
# ---------------------------------------------------------------------------
def _dib_to_image(memdc, bmp, w, h) -> Image.Image:
    bi = BITMAPINFO()
    bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bi.bmiHeader.biWidth = w
    bi.bmiHeader.biHeight = -h          # top-down
    bi.bmiHeader.biPlanes = 1
    bi.bmiHeader.biBitCount = 32
    bi.bmiHeader.biCompression = 0      # BI_RGB
    buf = ctypes.create_string_buffer(w * h * 4)
    n = gdi32.GetDIBits(memdc, bmp, 0, h, buf, ctypes.byref(bi), DIB_RGB_COLORS)
    if n != h:
        raise CaptureError(f"GetDIBits scanlines {n}/{h}")
    return Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1).copy()


def _grab(hwnd: int, rect: tuple, how: str) -> Image.Image:
    x, y, w, h = rect
    if w <= 0 or h <= 0 or w > 8000 or h > 8000:
        raise CaptureError(f"bad window rect {w}x{h}")
    screen_src = how == "screen"
    src_dc = user32.GetDC(None) if screen_src else user32.GetWindowDC(hwnd)
    if not src_dc:
        raise CaptureError("GetDC/GetWindowDC failed")
    mem_dc = gdi32.CreateCompatibleDC(src_dc)
    bmp = gdi32.CreateCompatibleBitmap(src_dc, w, h)
    old = gdi32.SelectObject(mem_dc, bmp)
    try:
        if how == "printwindow":
            ok = user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)
        elif how == "windowdc":
            ok = gdi32.BitBlt(mem_dc, 0, 0, w, h, src_dc, 0, 0, SRCCOPY)
        elif how == "screen":
            ok = gdi32.BitBlt(mem_dc, 0, 0, w, h, src_dc, x, y, SRCCOPY | CAPTUREBLT)
        else:
            raise CaptureError("unknown capture method " + how)
        if not ok:
            raise CaptureError(f"{how} returned failure (err={ctypes.get_last_error()})")
        return _dib_to_image(mem_dc, bmp, w, h)
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(None if screen_src else hwnd, src_dc)


def is_informative(img: Image.Image) -> bool:
    """Reject all-black / single-colour frames (typical failure of hidden windows)."""
    try:
        g = img.convert("L")
        st = ImageStat.Stat(g)
        mean, std = st.mean[0], st.stddev[0]
        return std > 2.5 and 0.5 < mean < 254.5
    except Exception:
        return False


def capture_window(hwnd: int, rect: tuple, allow_screen: bool = True) -> tuple[Image.Image, str, list[str]]:
    """Try PrintWindow -> BitBlt(window DC) -> BitBlt(screen) -> ImageGrab.
    Returns (image, method, attempts_log). Raises CaptureError if nothing worked."""
    attempts: list[str] = []
    ways = ["printwindow", "windowdc"]
    if allow_screen:
        ways.append("screen")
    for how in ways:
        try:
            im = _grab(hwnd, rect, how)
            ok = is_informative(im)
            attempts.append(f"{how}:{'ok' if ok else 'blank'}")
            if ok:
                return im, ("printwindow" if how == "printwindow" else ("bitblt_windowdc" if how == "windowdc" else "bitblt_screen")), attempts
        except Exception as e:
            attempts.append(f"{how}:err({type(e).__name__}: {str(e)[:50]})")
    if allow_screen:
        try:
            x, y, w, h = rect
            im = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
            ok = is_informative(im)
            attempts.append(f"imagegrab:{'ok' if ok else 'blank'}")
            if ok:
                return im, "imagegrab", attempts
        except Exception as e:
            attempts.append(f"imagegrab:err({type(e).__name__}: {str(e)[:50]})")
    raise CaptureError("; ".join(attempts))


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------
def get_capture(agent: str, wake: bool = False) -> dict:
    """Find + capture one agent window. Always returns a dict; never raises.

    wake=True first restores a minimized / foregrounds a covered agent window
    (short settle delay) so the capture shows it; missing windows are skipped.
    """
    t0 = time.perf_counter()
    rule = RULES[agent]
    label = rule["label"]
    out = {
        "agent": agent, "label": label, "ok": False, "reason": "error",
        "message": "", "detail": "", "image": None, "method": None,
        "window": None, "candidates": [], "exe_running": False, "cli_processes": 0,
        "capture_ms": 0.0, "attempts": [], "wake": None,
    }
    try:
        if wake:
            out["wake"] = wake_window(agent)
        res = find_window(agent)
        out["exe_running"] = res["exe_running"]
        out["cli_processes"] = res["cli_processes"]
        out["candidates"] = res["candidates"]
        w = res.get("window")
        if w is None:
            reason = res.get("reason") or "not_running"
            out["reason"] = reason
            if reason == "minimized":
                out["message"] = f"{label} 窗口已最小化"
                out["detail"] = "请先在电脑上还原该窗口，再点 [ 刷新 ]"
            elif reason == "hidden":
                out["message"] = f"{label} 窗口未显示"
                out["detail"] = "进程在后台运行，但窗口已隐藏或缩到托盘"
            elif reason == "no_window":
                out["message"] = f"{label} 窗口未找到"
                out["detail"] = "进程在运行，但当前没有可见窗口"
            else:
                out["message"] = f"{label} 当前未运行"
                if agent == "antigravity" and res.get("cli_processes", 0) > 0:
                    out["detail"] = f"桌面端未启动 · agy CLI 进程 {res['cli_processes']} 个"
                elif not res.get("exe_running"):
                    out["detail"] = f"未检测到 {rule['exe'][0]} 进程"
                else:
                    out["detail"] = "未检测到可见窗口"
            out["capture_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            return out

        # visible window found -> capture
        out["window"] = {
            "hwnd": w["hwnd"], "pid": w["pid"], "exe": w["exe"], "class": w["class"],
            "title": w["title"], "rect": list(w["rect"]),
        }
        try:
            img, method, attempts = capture_window(w["hwnd"], w["rect"], allow_screen=True)
            out.update(ok=True, reason="ok", image=img, method=method, attempts=attempts,
                       message="", detail="")
        except Exception as e:
            out.update(ok=False, reason="capture_failed", message=f"{label} 截屏失败",
                       detail="PrintWindow / BitBlt 均未取到有效画面", attempts=[str(e)[:200]])
    except Exception as e:  # never propagate to the HTTP layer
        out.update(ok=False, reason="error", message=f"{label} 截屏异常", detail=f"{type(e).__name__}: {str(e)[:80]}")
    out["capture_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


if __name__ == "__main__":
    import json
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    agents = sys.argv[1:] or list(AGENT_KEYS)
    for ag in agents:
        r = get_capture(ag)
        s = {k: v for k, v in r.items() if k != "image"}
        s["image_size"] = list(r["image"].size) if r["image"] is not None else None
        print(json.dumps(s, ensure_ascii=False))
        if r["image"] is not None:
            r["image"].save(os.path.join(os.environ.get("TEMP", "."), f"cap_{ag}.png"))
