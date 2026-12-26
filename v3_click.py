# -*- coding: utf-8 -*-
"""v3 touch-through click-back (触控回传): map a Kindle tap on the screenshot
page back to the physical screen pixel of the captured desktop window and
synthesize ONE real left click (SendInput) after safety checks.

Coordinate chain (all in physical pixels, process is Per-Monitor DPI Aware v2):
  tap (tx, ty) in the 600x800 page
    -> main-area coords (tx, ty - 52) inside the 600x660 picture area
    -> overview: u=(tx-ox)/nw, v=(my-oy)/nh   (must be inside content_rect, else miss)
       zoom    : u=tx/600, v=my/660           (600:660 area == zoom crop 1:1)
    -> source-capture pixel  (sx, sy)
    -> window-relative pixel (sx * win_w/src_w, sy * win_h/src_h)
    -> screen physical pixel (win_left + wx, win_top + wy)
PrintWindow(PW_RENDERFULLCONTENT) bitmaps span exactly GetWindowRect (including
the invisible DWM resize borders, which appear as a uniform light margin), so
bitmap pixel == window-relative physical pixel == screen pixel - rect origin.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time

from v2_render import SHOT_MAIN_W, SHOT_MAIN_H, SHOT_MAIN_Y

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# ---- prototypes -------------------------------------------------------------
user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindow.restype = wt.BOOL
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL
user32.IsIconic.argtypes = [wt.HWND]
user32.IsIconic.restype = wt.BOOL
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetWindowRect.restype = wt.BOOL
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wt.HWND
user32.OpenInputDesktop.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
user32.OpenInputDesktop.restype = wt.HANDLE
user32.CloseDesktop.argtypes = [wt.HANDLE]
user32.CloseDesktop.restype = wt.BOOL
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
user32.AttachThreadInput.restype = wt.BOOL
user32.BringWindowToTop.argtypes = [wt.HWND]
user32.BringWindowToTop.restype = wt.BOOL
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.SetForegroundWindow.restype = wt.BOOL
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.ShowWindow.restype = wt.BOOL
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wt.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.GetCursorPos.restype = wt.BOOL
user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
user32.GetAncestor.restype = wt.HWND
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wt.DWORD

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("union", _INPUTUNION)]


user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wt.UINT
try:
    user32.SwitchToThisWindow.argtypes = [wt.HWND, wt.BOOL]
    user32.SwitchToThisWindow.restype = None
except Exception:
    pass

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_MOVE = 0x0001
KEYEVENTF_KEYUP = 0x0002
VK_MENU = 0x12
GA_ROOT = 2
SW_SHOW = 5
SW_RESTORE = 9
DESKTOP_READOBJECTS = 0x0001
DESKTOP_SWITCHDESKTOP = 0x0100


# ---------------------------------------------------------------------------
# pure coordinate mapping (unit-testable without any Win32 call)
# ---------------------------------------------------------------------------
def compute_target(click_map: dict | None, tx: int, ty: int) -> dict:
    """Map page tap (tx, ty) -> window-relative / screen physical coordinates."""
    res = {"hit": False, "reason": "", "mode": "", "u": None, "v": None,
           "src_x": None, "src_y": None, "win_x": None, "win_y": None,
           "screen_x": None, "screen_y": None}
    if not click_map:
        res["reason"] = "no_map"
        return res
    mode = click_map.get("mode")
    res["mode"] = mode or ""
    try:
        sw, sh = click_map["src_size"]
        left, top, ww, wh = click_map["win_rect"]
    except Exception:
        res["reason"] = "no_map"
        return res
    if not (sw and sh and ww and wh):
        res["reason"] = "no_map"
        return res
    my = ty - SHOT_MAIN_Y          # main picture area starts at y=52
    if mode == "overview":
        try:
            ox, oy, nw, nh = click_map["content_rect"]
        except Exception:
            res["reason"] = "no_map"
            return res
        if not (ox <= tx < ox + nw and oy <= my < oy + nh):
            res["reason"] = "outside_image"
            return res
        u = (tx - ox) / float(nw)
        v = (my - oy) / float(nh)
        src_x = u * sw
        src_y = v * sh
    elif mode == "zoom":
        try:
            x0, y0, x1, y1 = click_map["zoom_box"]
        except Exception:
            res["reason"] = "no_map"
            return res
        if not (0 <= tx < SHOT_MAIN_W and 0 <= my < SHOT_MAIN_H):
            res["reason"] = "outside_image"
            return res
        u = tx / float(SHOT_MAIN_W)
        v = my / float(SHOT_MAIN_H)
        src_x = x0 + u * (x1 - x0)
        src_y = y0 + v * (y1 - y0)
    else:
        res["reason"] = "bad_mode"
        return res
    win_x = src_x * ww / float(sw)
    win_y = src_y * wh / float(sh)
    res.update({
        "hit": True, "u": round(u, 5), "v": round(v, 5),
        "src_x": round(src_x, 2), "src_y": round(src_y, 2),
        "win_x": round(win_x, 2), "win_y": round(win_y, 2),
        "screen_x": int(round(left + win_x)), "screen_y": int(round(top + win_y)),
    })
    return res


# ---------------------------------------------------------------------------
# environment checks
# ---------------------------------------------------------------------------
def desktop_locked() -> bool:
    """True when the input desktop is not reachable (lock screen / secure desktop / UAC)."""
    try:
        h = user32.OpenInputDesktop(0, False, DESKTOP_READOBJECTS | DESKTOP_SWITCHDESKTOP)
        if not h:
            return True
        try:
            user32.CloseDesktop(h)
        except Exception:
            pass
    except Exception:
        return True
    try:
        return not user32.GetForegroundWindow()
    except Exception:
        return False


def _window_rect(hwnd) -> tuple[int, int, int, int] | None:
    r = wt.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))


def _send_mouse(flag: int) -> bool:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.union.mi = MOUSEINPUT(0, 0, 0, flag, 0, 0)
    n = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    return n == 1


def _send_alt_tap():
    for flag in (0, KEYEVENTF_KEYUP):
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        inp.union.ki = KEYBDINPUT(VK_MENU, 0, flag, 0, 0)
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _foreground_is(hwnd) -> bool:
    fg = user32.GetForegroundWindow()
    if not fg:
        return False
    if fg == hwnd:
        return True
    try:
        return user32.GetAncestor(fg, GA_ROOT) == hwnd
    except Exception:
        return False


def _bring_to_front(hwnd) -> bool:
    """Gently bring the target window to the foreground (no clicks, no keys in the window)."""
    try:
        if _foreground_is(hwnd):
            return True
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        cur_tid = int(kernel32.GetCurrentThreadId())
        fg = user32.GetForegroundWindow()
        fg_tid = int(user32.GetWindowThreadProcessId(fg, None)) if fg else 0
        tgt_tid = int(user32.GetWindowThreadProcessId(hwnd, None))
        attached: list[int] = []
        if fg_tid and fg_tid != cur_tid:
            if user32.AttachThreadInput(cur_tid, fg_tid, True):
                attached.append(fg_tid)
        if tgt_tid and tgt_tid != cur_tid and tgt_tid not in attached:
            if user32.AttachThreadInput(cur_tid, tgt_tid, True):
                attached.append(tgt_tid)
        try:
            user32.BringWindowToTop(hwnd)
            user32.ShowWindow(hwnd, SW_SHOW)
            user32.SetForegroundWindow(hwnd)
            if not _foreground_is(hwnd):
                try:
                    user32.SwitchToThisWindow(hwnd, True)
                except Exception:
                    pass
            if not _foreground_is(hwnd):
                _send_alt_tap()                    # releases the foreground lock
                user32.SetForegroundWindow(hwnd)
        finally:
            for t in attached:
                user32.AttachThreadInput(cur_tid, t, False)
        time.sleep(0.06)
        return _foreground_is(hwnd)
    except Exception:
        return False


def _refuse(out: dict, reason: str, notice: str) -> dict:
    out.update(status="refused", reason=reason, notice=notice)
    return out


# ---------------------------------------------------------------------------
# main entry: validate, optionally dry-run, else really click once
# ---------------------------------------------------------------------------
def execute_click(click_map: dict | None, tx: int, ty: int, dry_run: bool = False,
                  settle_s: float = 0.12) -> dict:
    t0 = time.perf_counter()
    out = {"status": "refused", "reason": "", "notice": "", "target": "", "screen_x": None,
           "screen_y": None, "map": None, "dry_run": bool(dry_run), "executed": False, "ms": 0.0}

    tgt = compute_target(click_map, tx, ty)
    out["map"] = tgt
    if not tgt["hit"]:
        out.update(status="miss", reason=tgt.get("reason") or "no_map", notice="未命中窗口，未点击")
        out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return out
    wx, wy = int(tgt["screen_x"]), int(tgt["screen_y"])
    out.update(target=f"{wx},{wy}", screen_x=wx, screen_y=wy)

    # ---- window checks (no input sent yet) -----------------------------------
    hwnd = int(click_map["hwnd"])
    if not user32.IsWindow(hwnd):
        return _done(out, t0, _refuse(out, "window_gone", "窗口已关闭，未执行点击"))
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if click_map.get("pid") and int(pid.value) != int(click_map["pid"]):
        return _done(out, t0, _refuse(out, "window_changed", "窗口已变化，未执行点击"))
    if user32.IsIconic(hwnd):
        return _done(out, t0, _refuse(out, "minimized", "窗口已最小化，未执行点击"))
    if not user32.IsWindowVisible(hwnd):
        return _done(out, t0, _refuse(out, "hidden", "窗口不可用，未执行点击"))
    if desktop_locked():
        return _done(out, t0, _refuse(out, "locked", "电脑已锁屏，未执行点击"))
    fresh = _window_rect(hwnd)
    if fresh is None:
        return _done(out, t0, _refuse(out, "window_gone", "窗口已关闭，未执行点击"))
    stored = tuple(int(v) for v in click_map["win_rect"])
    if fresh != stored:
        # window moved/resized since the screenshot: the stored mapping is stale
        return _done(out, t0, _refuse(out, "window_moved", "窗口已移动，请刷新后再点"))

    if dry_run:
        out.update(status="dry_run", reason="dry_run", notice=f"演练落点 ({wx},{wy}) 未点击")
        return _done(out, t0, out)

    # ---- bring target to foreground; only click if it really is foreground -----
    if not _bring_to_front(hwnd):
        return _done(out, t0, _refuse(out, "not_foreground", "未能置前，未执行点击"))
    time.sleep(settle_s)
    if not _foreground_is(hwnd):
        return _done(out, t0, _refuse(out, "not_foreground", "未能置前，未执行点击"))
    fresh2 = _window_rect(hwnd)
    if fresh2 != stored:
        return _done(out, t0, _refuse(out, "window_moved", "窗口已移动，请刷新后再点"))
    if desktop_locked():
        return _done(out, t0, _refuse(out, "locked", "电脑已锁屏，未执行点击"))

    # ---- one real left click at the physical screen coordinates ----------------
    old = wt.POINT()
    user32.GetCursorPos(ctypes.byref(old))
    out["cursor_old"] = [int(old.x), int(old.y)]
    placed = False
    cur = wt.POINT()
    for _attempt in range(3):                 # tolerate a physical mouse nudge
        set_ok = bool(user32.SetCursorPos(wx, wy))
        out["set_ok"] = set_ok
        out["set_err"] = int(ctypes.get_last_error())
        if not set_ok:
            time.sleep(0.04)
            continue
        time.sleep(0.035)
        user32.GetCursorPos(ctypes.byref(cur))
        out["cursor_readback"] = [int(cur.x), int(cur.y)]
        if abs(cur.x - wx) <= 1 and abs(cur.y - wy) <= 1:
            placed = True
            break
        time.sleep(0.03)
    if not placed:
        return _done(out, t0, _refuse(out, "cursor_failed", "光标定位失败，未点击"))
    ok_down = _send_mouse(MOUSEEVENTF_LEFTDOWN)
    time.sleep(0.05)
    ok_up = _send_mouse(MOUSEEVENTF_LEFTUP)
    time.sleep(0.04)
    try:
        user32.SetCursorPos(old.x, old.y)     # put the cursor back where it was
    except Exception:
        pass
    if not (ok_down and ok_up):
        return _done(out, t0, _refuse(out, "sendinput_failed", "点击发送失败，未执行"))
    out.update(status="executed", reason="", notice=f"已点击 ({wx},{wy})", executed=True)
    return _done(out, t0, out)


def _done(out: dict, t0: float, val: dict) -> dict:
    out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


if __name__ == "__main__":
    import json
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    import v2_windows
    print("dpi:", json.dumps(v2_windows.dpi_awareness_info(), ensure_ascii=False))
    print("sizeof(INPUT)=", ctypes.sizeof(INPUT))
    print("desktop_locked:", desktop_locked())
