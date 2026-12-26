# -*- coding: utf-8 -*-
"""v3 real Win32 click-back acceptance test on a harmless local Tk test window.

Proves, without touching any production window:
  * process DPI awareness = Per-Monitor v2 (GetWindowRect == PrintWindow bitmap size)
  * overview (1x) and zoom (2.2x) tap -> screen coordinate mapping is exact
  * one real synthetic left click (SendInput after bring-to-front) lands on the
    intended pixel of the captured test window (0 px offset), the session
    returns to read-only (click_mode False) automatically, waits ~0.55 s and
    recaptures the updated test window ("已点击 (wx,wy)" notice)
  * dry-run computes the target without clicking and keeps the arm state
  * a minimised window is refused and disarms click_mode
Saves evidence: v3_shot_armed_clicktest.png, v3_shot_after_click.png,
v3_shot_after_click_zoom.png, v3_clicktest.txt
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import time

import tkinter as tk

import v2_image
import v2_render
import v2_session
import v2_windows
import v3_click

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "evidence")
os.makedirs(OUT, exist_ok=True)
lines: list[str] = []
results: list[tuple[bool, str]] = []


def log(s=""):
    print(s)
    lines.append(s)


def check(cond, msg):
    results.append((bool(cond), msg))
    log(("PASS " if cond else "FAIL ") + msg)


# ---------------------------------------------------------------------------
# Tk test window
# ---------------------------------------------------------------------------
class TestWin:
    def __init__(self):
        self.clicks: list[dict] = []
        self.root = tk.Tk()
        self.root.title("KindleClickTestV3")
        self.root.geometry("900x560+280+220")
        self.root.configure(bg="white")
        self.canvas = tk.Canvas(self.root, width=900, height=560, bg="white", highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        c = self.canvas
        c.create_rectangle(8, 8, 438, 552, fill="#e8e8e8", outline="#222222", width=3)
        c.create_text(223, 70, text="REGION A", font=("Arial", 34, "bold"), fill="#111111")
        c.create_text(223, 120, text="left column  x 0..440", font=("Arial", 18), fill="#333333")
        c.create_rectangle(458, 8, 892, 268, fill="#dcdcdc", outline="#222222", width=3)
        c.create_text(675, 70, text="REGION B", font=("Arial", 34, "bold"), fill="#111111")
        c.create_text(675, 120, text="right top", font=("Arial", 18), fill="#333333")
        c.create_rectangle(458, 288, 892, 552, fill="#efefef", outline="#222222", width=3)
        c.create_text(675, 350, text="REGION C", font=("Arial", 34, "bold"), fill="#111111")
        c.create_text(675, 400, text="right bottom", font=("Arial", 18), fill="#333333")
        for i, (x, y) in enumerate([(120, 460), (240, 460), (120, 520), (700, 500)]):
            c.create_rectangle(x - 42, y - 20, x + 42, y + 20, fill="white", outline="#111111", width=2)
            c.create_text(x, y, text=f"BTN {i+1}", font=("Arial", 14, "bold"), fill="#111111")
        self.counter = c.create_text(223, 170, text="clicks: 0", font=("Arial", 20, "bold"), fill="#000000",
                                     tags="counter")
        self.root.bind("<Button-1>", self._on_click, add="+")
        self.pump(0.8)
        self.hwnd = int(self.root.wm_frame(), 16)
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.pump(0.3)
        self.root.attributes("-topmost", False)
        self.root.focus_force()
        self.pump(0.3)

    def pump(self, seconds: float):
        end = time.time() + seconds
        while time.time() < end:
            try:
                self.root.update()
            except tk.TclError:
                break
            time.sleep(0.01)

    def _on_click(self, ev):
        rec = {"x_root": int(ev.x_root), "y_root": int(ev.y_root), "x": int(ev.x), "y": int(ev.y),
               "widget": str(ev.widget), "t": round(time.time(), 3)}
        self.clicks.append(rec)
        self.canvas.create_oval(ev.x - 7, ev.y - 7, ev.x + 7, ev.y + 7, fill="#000000", outline="")
        self.canvas.create_line(ev.x - 12, ev.y, ev.x + 12, ev.y, fill="#000000", width=2)
        self.canvas.create_line(ev.x, ev.y - 12, ev.x, ev.y + 12, fill="#000000", width=2)
        self.canvas.itemconfigure("counter", text=f"clicks: {len(self.clicks)}")
        try:
            with open(os.path.join(OUT, "v3_clicktest_clicks.json"), "w", encoding="utf-8") as f:
                json.dump(self.clicks, f, ensure_ascii=False, indent=1)
        except Exception:
            pass

    def rect(self):
        return v2_windows._rect_of(self.hwnd)

    def client_origin(self):
        return int(self.canvas.winfo_rootx()), int(self.canvas.winfo_rooty())

    def close(self):
        try:
            self.root.destroy()
        except Exception:
            pass


def center(rect):
    return ((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2)


def get_page_tap_from_uv(meta: dict, u: float, v: float) -> tuple[int, int]:
    """Page tap (tx, ty) that lands on overview image-normalised (u, v)."""
    ox, oy, nw, nh = meta["content_rect"]
    tx = int(round(ox + u * nw))
    ty = int(round(v2_render.SHOT_MAIN_Y + oy + v * nh))
    return tx, ty


def main():
    dpi = v2_windows.dpi_awareness_info()
    log("=== v3 real click test @ %s ===" % time.strftime("%Y-%m-%d %H:%M:%S %z"))
    log("dpi: " + json.dumps(dpi, ensure_ascii=False))
    check(dpi.get("per_monitor_v2") is True, "process DPI awareness is Per-Monitor Aware v2 (verified via user32)")
    log(f"desktop_locked={v3_click.desktop_locked()} sizeof(INPUT)={ctypes.sizeof(v3_click.INPUT)}")

    tw = TestWin()
    try:
        rect = tw.rect()
        log(f"test window hwnd={tw.hwnd:#x} GetWindowRect={rect} canvas_origin={tw.client_origin()}")
        im, method, attempts = v2_windows.capture_window(tw.hwnd, rect, allow_screen=True)
        log(f"PrintWindow capture: method={method} size={im.size} attempts={attempts}")
        check(im.size == (rect[2], rect[3]), f"GetWindowRect size {rect[2]}x{rect[3]} == PrintWindow bitmap size {im.size[0]}x{im.size[1]} (no DPI mismatch)")

        # ---- evidence: compare with Orca window frame (read-only) ----------------
        try:
            oc = v2_windows.get_capture("orca")
            if oc.get("ok") and oc.get("window"):
                r = oc["window"]["rect"]
                check(oc["image"].size == (r[2], r[3]), f"Orca GetWindowRect {r[2]}x{r[3]} == PrintWindow bitmap {oc['image'].size[0]}x{oc['image'].size[1]}")
                dwm = ctypes.WinDLL("dwmapi")
                fr = wt.RECT()
                hr = dwm.DwmGetWindowAttribute(wt.HWND(oc["window"]["hwnd"]), 9, ctypes.byref(fr), ctypes.sizeof(fr))
                log(f"Orca DWM extended frame bounds hr={hr}: ({fr.left},{fr.top})-({fr.right},{fr.bottom}); GetWindowRect ({r[0]},{r[1]})-({r[0]+r[2]},{r[1]+r[3]}) -> invisible borders {(fr.left-r[0])},{fr.top-r[1]},{(r[0]+r[2])-fr.right},{(r[1]+r[3])-fr.bottom} px are part of the PrintWindow bitmap")
        except Exception as e:
            log(f"orca frame check skipped: {e}")

        # ---- wire the Tk window into the session as a fake agent "clicktest" -----
        orig_get_capture = v2_windows.get_capture

        def fake_get_capture(agent):
            if agent != "clicktest":
                return orig_get_capture(agent)
            tw.pump(0.06)                       # let Tk process the click & redraw before recapture
            r = tw.rect()
            t0 = time.perf_counter()
            img, m, att = v2_windows.capture_window(tw.hwnd, r, allow_screen=True)
            return {"agent": "clicktest", "label": "ClickTest", "ok": True, "reason": "ok", "message": "", "detail": "",
                    "image": img, "method": m, "attempts": att,
                    "window": {"hwnd": tw.hwnd, "pid": os.getpid(), "exe": "python.exe", "class": "TkTopLevel",
                               "title": "KindleClickTestV3", "rect": list(r)},
                    "candidates": [], "exe_running": True, "cli_processes": 0,
                    "capture_ms": round((time.perf_counter() - t0) * 1000, 1)}

        v2_windows.get_capture = fake_get_capture
        v2_session.AGENT_LABELS["clicktest"] = "ClickTest"
        s = v2_session.V2Session()
        s.page = "shot"
        s.agent = "clicktest"
        s.view_mode = "overview"
        s.cx, s.cy = v2_image.DEFAULT_CX, v2_image.DEFAULT_CY

        r0 = s._shot_action("test: open clicktest (overview)")
        check(r0["mode"] == "overview" and r0["capture"] == "ok" and r0["click_map"] is not None,
              f"overview frame has click_map (win_rect={r0['window_rect_str']}, content_rect={r0['content_rect']})")
        # ---------- TEST 1: overview, arm, real click, auto-disarm, recapture ----------
        u, v = 0.30, 0.62
        tx, ty = get_page_tap_from_uv(r0["info"], u, v)
        exp1 = v3_click.compute_target(r0["click_map"], tx, ty)
        log(f"TEST1 overview: tap page=({tx},{ty}) -> expected screen=({exp1['screen_x']},{exp1['screen_y']}) u={exp1['u']} v={exp1['v']} src=({exp1['src_x']},{exp1['src_y']})")
        r_arm = s.tap(*center(v2_render.SHOT_CLICK))
        check(r_arm["click_mode"] is True and s.click_mode is True, "[放大/点窗口] tap on [点窗口] arms click_mode (X-Click-Mode=1)")
        with open(os.path.join(OUT, "v3_shot_armed_clicktest.png"), "wb") as f:
            f.write(r_arm["png"])
        n0 = len(tw.clicks)
        t0 = time.perf_counter()
        r1 = s.tap(tx, ty)
        dt = (time.perf_counter() - t0) * 1000
        tw.pump(0.25)
        log(f"TEST1 result: status={r1['click_status']} target={r1['click_target']} click_mode={r1['click_mode']} notice={r1['notice']!r} total={dt:.0f}ms")
        with open(os.path.join(OUT, "v3_shot_after_click.png"), "wb") as f:
            f.write(r1["png"])
        check(r1["click_status"] == "executed", "armed main-area tap -> click status 'executed'")
        check(r1["click_target"] == f"{exp1['screen_x']},{exp1['screen_y']}", f"X-Click-Target {r1['click_target']} == computed ({exp1['screen_x']},{exp1['screen_y']})")
        check(r1["click_mode"] is False and s.click_mode is False, "click_mode automatically reset to False after one click (single-shot arm)")
        check(r1["notice"] == f"已点击 ({exp1['screen_x']},{exp1['screen_y']})", f"post-click frame notice: {r1['notice']!r}")
        check(len(tw.clicks) == n0 + 1, f"test window received exactly ONE real click (total {len(tw.clicks)})")
        got = tw.clicks[-1] if tw.clicks else {}
        check(got.get("x_root") == exp1["screen_x"] and got.get("y_root") == exp1["screen_y"],
              f"REAL CLICK screen coords x_root,y_root=({got.get('x_root')},{got.get('y_root')}) == expected ({exp1['screen_x']},{exp1['screen_y']}) -> offset ({got.get('x_root',0)-exp1['screen_x']},{got.get('y_root',0)-exp1['screen_y']}) px")
        cox, coy = tw.client_origin()
        exp_cx = exp1["src_x"] - (cox - rect[0])
        exp_cy = exp1["src_y"] - (coy - rect[1])
        check(abs(got.get("x", -999) - exp_cx) <= 1.0 and abs(got.get("y", -999) - exp_cy) <= 1.0,
              f"click landed on the intended canvas pixel: got ({got.get('x')},{got.get('y')}) vs expected ({exp_cx:.1f},{exp_cy:.1f}) from overview mapping")
        check(dt >= 0.55 * 1000, f"tap handling waited ~0.55 s before recapturing (total {dt:.0f} ms incl. recapture/render)")

        # ---------- TEST 2: zoom 2.2x, arm, real click, auto-disarm ----------------------
        r_zoom = s.tap(*center(v2_render.SHOT_ZOOM))   # [放大]
        check(r_zoom["mode"] == "zoom" and r_zoom["zoom_center"] == "0.500,0.550", "tap [放大] -> zoom @0.500,0.550")
        zx, zy = 170, v2_render.SHOT_MAIN_Y + 430          # arbitrary point in the zoomed picture
        exp2 = v3_click.compute_target(r_zoom["click_map"], zx, zy)
        log(f"TEST2 zoom: tap page=({zx},{zy}) -> expected screen=({exp2['screen_x']},{exp2['screen_y']}) src=({exp2['src_x']},{exp2['src_y']}) zoom_box={r_zoom['zoom_box_str']}")
        r_arm2 = s.tap(*center(v2_render.SHOT_CLICK))
        check(r_arm2["click_mode"] is True and r_arm2["mode"] == "zoom", "arm in zoom state keeps mode=zoom, click_mode=1")
        n1 = len(tw.clicks)
        r2 = s.tap(zx, zy)
        tw.pump(0.25)
        log(f"TEST2 result: status={r2['click_status']} target={r2['click_target']} click_mode={r2['click_mode']} notice={r2['notice']!r} click_info={r2.get('click')}")
        with open(os.path.join(OUT, "v3_shot_after_click_zoom.png"), "wb") as f:
            f.write(r2["png"])
        check(r2["click_status"] == "executed" and r2["click_target"] == f"{exp2['screen_x']},{exp2['screen_y']}",
              f"zoom-mode click executed at {r2['click_target']} == computed ({exp2['screen_x']},{exp2['screen_y']})")
        check(r2["mode"] == "zoom" and r2["zoom_center"] == "0.500,0.550" and r2["click_mode"] is False,
              "post-click frame keeps zoom 0.500,0.550 and is read-only again")
        got2 = tw.clicks[-1] if len(tw.clicks) > n1 else {}
        check(len(tw.clicks) == n1 + 1 and got2.get("x_root") == exp2["screen_x"] and got2.get("y_root") == exp2["screen_y"],
              f"REAL CLICK (zoom) landed at ({got2.get('x_root')},{got2.get('y_root')}) == expected ({exp2['screen_x']},{exp2['screen_y']}) -> offset ({got2.get('x_root',0)-exp2['screen_x']},{got2.get('y_root',0)-exp2['screen_y']}) px")

        # ---------- TEST 3: dry_run keeps arm, sends nothing ------------------------------
        s.tap(*center(v2_render.SHOT_CLICK))          # arm again
        n2 = len(tw.clicks)
        r3 = s.tap(300, 382, dry_run=True)
        tw.pump(0.15)
        check(r3["click_status"] == "dry_run" and r3["click_target"] != "" and r3["click_mode"] is True and len(tw.clicks) == n2,
              f"dry_run=1 computes target {r3['click_target']} without clicking and keeps click_mode=1")
        # ---------- TEST 4: refusal when minimised, auto-disarm -----------------------------
        tw.root.iconify()
        tw.pump(0.4)
        r4 = s.tap(300, 382)
        check(r4["click_status"] == "refused" and r4["click_reason"] == "minimized" and r4["click_mode"] is False and len(tw.clicks) == n2,
              f"minimised window -> refused ({r4['click_reason']}), no click sent, click_mode reset (notice={r4['notice']!r})")
        tw.root.deiconify()
        tw.pump(0.5)

        # ---------- TEST 5: pure mapping unit checks -------------------------------------
        cm_ov = {"mode": "overview", "win_rect": [100, 50, 1294, 1039], "src_size": [1294, 1039],
                 "content_rect": [0, 89, 600, 482]}
        t_ov = v3_click.compute_target(cm_ov, 400, 560)
        check(t_ov["hit"] and t_ov["screen_x"] == round(100 + 400 / 600 * 1294) and t_ov["screen_y"] == round(50 + (560 - 52 - 89) / 482 * 1039),
              f"unit overview mapping: (400,560) -> {t_ov['screen_x']},{t_ov['screen_y']} (u={t_ov['u']}, v={t_ov['v']})")
        miss = v3_click.compute_target(cm_ov, 6, 60)
        check(not miss["hit"] and miss["reason"] == "outside_image", "unit overview white-margin tap -> miss/outside_image (no click)")
        cm_z = {"mode": "zoom", "win_rect": [100, 50, 1294, 1039], "src_size": [1294, 1039], "zoom_box": [353, 248, 941, 895]}
        t_z = v3_click.compute_target(cm_z, 300, 382)
        check(t_z["hit"] and t_z["src_x"] == 647.0 and t_z["src_y"] == 571.5 and t_z["screen_x"] == 747 and t_z["screen_y"] == 622,
              f"unit zoom mapping: (300,382) -> src ({t_z['src_x']},{t_z['src_y']}) -> screen {t_z['screen_x']},{t_z['screen_y']}")

        v2_windows.get_capture = orig_get_capture
    finally:
        tw.close()

    ok = all(c for c, _ in results)
    log(f"=== v3 click test: {sum(1 for c, _ in results if c)}/{len(results)} passed -> {'ALL PASS' if ok else 'SOME FAILED'} ===")
    with open(os.path.join(OUT, "v3_clicktest.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
