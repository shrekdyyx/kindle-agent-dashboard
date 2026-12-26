# -*- coding: utf-8 -*-
"""HTTP acceptance test for the v3 interactive dashboard (live server, SAFE:
only dry-run click-through on production windows, never a real click on Orca/DSH).

Flow (evidence prefix "v3_"):
  /view -> home (+ /status.json has recently_completed + tracker)
  Orca card -> overview -> [放大] zoom -> [还原] overview -> tap picture -> zoom
  -> [点窗口] armed -> dry_run tap in zoom (X-Click-Status=dry_run, target checked
     against X-Zoom-Box / X-Window-Rect) -> [取消点] -> arm again -> [刷新]
     (stays zoom + centre, click_mode off) -> tap picture -> overview
  -> arm in overview -> tap on the white margin -> miss/outside_image, disarmed,
     nothing clicked -> [返回] -> re-enter Orca: overview + click_mode 0 -> back
  DSH card -> overview -> [放大] -> arm -> dry_run tap -> target check -> [取消点] -> back
  Antigravity card -> overview placeholder -> back
  home [刷新] / header no-hit / [退出] -> X-Action: exit
  /screenshot.png previews + legacy endpoints
Usage: python v2_selftest.py [base_url] [evidence_dir] [prefix]
"""
from __future__ import annotations

import io
import json
import os
import sys
import time
import urllib.error
import urllib.request

from PIL import Image

import v2_render

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
OUT = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "evidence")
PFX = sys.argv[3] if len(sys.argv) > 3 else "v3_"
os.makedirs(OUT, exist_ok=True)

lines: list[str] = []


def log(s=""):
    print(s)
    lines.append(s)


def center(rect):
    return ((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2)


def get(path: str, save_as: str | None = None):
    url = BASE + path
    t0 = time.perf_counter()
    req = urllib.request.Request(url, headers={"User-Agent": "kindle-v3-selftest"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            code, headers, body = r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        code, headers, body = e.code, dict(e.headers), e.read()
    ms = (time.perf_counter() - t0) * 1000
    h = {k.lower(): v for k, v in headers.items()}
    info = ""
    if h.get("content-type", "").startswith("image/"):
        try:
            im = Image.open(io.BytesIO(body))
            info = f"png={im.size[0]}x{im.size[1]} mode={im.mode} dpi={im.info.get('dpi')} bytes={len(body)}"
            if (im.size, im.mode) != ((600, 800), "L"):
                info += " !! UNEXPECTED PNG FORMAT"
        except Exception as e:
            info = f"BAD IMAGE {e}"
    elif h.get("content-type", "").startswith("application/json"):
        info = f"json bytes={len(body)}"
    if save_as:
        with open(os.path.join(OUT, save_as), "wb") as f:
            f.write(body)
        info += f" -> {save_as}"
    log(f"GET {path}\n    HTTP {code} in {ms:.0f}ms | X-Action={h.get('x-action', '-')} X-Page={h.get('x-page', '-')} "
        f"X-Agent={h.get('x-agent', '-')} X-Mode={h.get('x-mode', '-')} X-Zoom-Center={h.get('x-zoom-center', '-')} "
        f"X-Zoom-Ratio={h.get('x-zoom-ratio', '-')} X-Zoom-Box={h.get('x-zoom-box', '-')} "
        f"X-Window-Rect={h.get('x-window-rect', '-')} X-Click-Mode={h.get('x-click-mode', '-')} "
        f"X-Click-Status={h.get('x-click-status', '-')} X-Click-Target={h.get('x-click-target', '-')} "
        f"X-Click-Reason={h.get('x-click-reason', '-')} X-Batt={h.get('x-batt', '-')} X-Chg={h.get('x-chg', '-')} "
        f"X-Capture={h.get('x-capture', '-')} "
        f"X-Capture-Ms={h.get('x-capture-ms', '-')} X-Total-Ms={h.get('x-total-ms', '-')} "
        f"X-Tap=[{h.get('x-tap', '-')}]\n    {info}")
    return code, h, body


def tap(x, y, save_as=None, expect_action=None, expect_extra=None, dry_run=False, batt=None, chg=None):
    path = f"/tap?x={x}&y={y}" + ("&dry_run=1" if dry_run else "")
    if batt is not None:
        path += f"&batt={batt}"
    if chg is not None:
        path += f"&chg={chg}"
    code, h, body = get(path, save_as)
    ok = code == 200
    if expect_action and h.get("x-action") != expect_action:
        ok = False
        log(f"    !! EXPECTED X-Action={expect_action} got {h.get('x-action')}")
    for k, v in (expect_extra or {}).items():
        if h.get(k.lower()) != v:
            ok = False
            log(f"    !! EXPECTED {k}={v} got {h.get(k.lower())}")
    log(f"    => {'PASS' if ok else 'FAIL'}")
    return ok, h


def expected_target(h):
    """Recompute the screen coordinate of a dry-run tap from X-Window-Rect + X-Zoom-Box."""
    left, top, ww, wh = (int(v) for v in h["x-window-rect"].split(","))
    # X-Tap starts with "x=<int>,y=<int>"
    head = h["x-tap"].split(" ")[0]
    xs, ys = head.split(",")
    tx, ty = int(xs.split("=")[1]), int(ys.split("=")[1])
    my = ty - v2_render.SHOT_MAIN_Y
    if h["x-mode"] == "zoom":
        x0, y0, x1, y1 = (int(v) for v in h["x-zoom-box"].split(","))
        sx = x0 + (tx / 600.0) * (x1 - x0)
        sy = y0 + (my / 660.0) * (y1 - y0)
    else:
        return None
    # PrintWindow capture spans GetWindowRect, so src pixels == window pixels here
    return int(round(left + sx)), int(round(top + sy))


def main():
    all_ok = True
    log(f"=== v3 HTTP acceptance @ {BASE} ({time.strftime('%Y-%m-%d %H:%M:%S %z')}) ===")

    # ---- /view home + /status.json v3 fields ---------------------------------
    code, h, _ = get("/view", PFX + "home.png")
    all_ok &= (code == 200 and h.get("x-action") == "render" and h.get("x-page") == "home")
    code, h, body = get("/status.json", PFX + "status.json")
    try:
        st = json.loads(body.decode("utf-8"))
        rc = st.get("recently_completed")
        tr = st.get("tracker") or {}
        ok = code == 200 and isinstance(rc, dict) and all(k in rc for k in ("orca", "dsh", "antigravity")) \
            and "interval_s" in tr and 5 <= float(tr.get("interval_s", 0)) <= 10 and tr.get("polls", 0) >= 1
        log(f"    status.json: recently_completed keys={list(rc.keys()) if isinstance(rc, dict) else rc} tracker={tr}")
        log(f"    => {'PASS' if ok else 'FAIL'} (v3 status fields)")
        all_ok &= ok
    except Exception as e:
        log(f"    !! status.json v3 fields check failed: {e}")
        all_ok = False

    # ==== v3.1 battery: none reported -> clean header; 85/0, 15/0 (low), 62/1 (charging) ====
    # (this section runs against a freshly restarted service: session battery is empty)
    ok, h = tap(*center(v2_render.CARD_RECTS["orca"]), PFX + "shot_nobatt.png", "render",
                {"X-Page": "shot", "X-Agent": "orca", "X-Mode": "overview", "X-Batt": "", "X-Chg": ""})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_BACK), None, "render", {"X-Page": "home", "X-Batt": ""})
    all_ok &= ok
    code, h, _ = get("/view?batt=85&chg=0", PFX + "home_batt.png")
    all_ok &= (code == 200 and h.get("x-page") == "home" and h.get("x-batt") == "85" and h.get("x-chg") == "0")
    ok, h = tap(*center(v2_render.CARD_RECTS["orca"]), None, "render",
                {"X-Page": "shot", "X-Mode": "overview", "X-Batt": "85", "X-Chg": "0"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_ZOOM), None, "render", {"X-Mode": "zoom", "X-Batt": "85", "X-Chg": "0"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_ZOOM), None, "render", {"X-Mode": "overview", "X-Batt": "85", "X-Chg": "0"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_BACK), None, "render", {"X-Page": "home", "X-Batt": "85", "X-Chg": "0"})
    all_ok &= ok
    code, h, _ = get("/view?batt=15&chg=0", PFX + "home_low.png")
    all_ok &= (code == 200 and h.get("x-batt") == "15" and h.get("x-chg") == "0")
    ok, h = tap(*center(v2_render.CARD_RECTS["orca"]), PFX + "shot_batt.png", "render",
                {"X-Page": "shot", "X-Agent": "orca", "X-Mode": "overview", "X-Batt": "62", "X-Chg": "1"},
                batt=62, chg=1)
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_BACK), None, "render", {"X-Page": "home", "X-Batt": "62", "X-Chg": "1"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.HOME_EXIT), "v31_bye.png", "exit", {"X-Action": "exit"})
    all_ok &= ok
    code, h, _ = get("/view?batt=62&chg=1", None)
    all_ok &= (code == 200 and h.get("x-batt") == "62" and h.get("x-chg") == "1")

    # ---- Orca: overview / zoom toggle / armed dry-run / refresh / miss --------
    ok, h = tap(*center(v2_render.CARD_RECTS["orca"]), PFX + "shot_orca_overview.png", "render",
                {"X-Page": "shot", "X-Agent": "orca", "X-Mode": "overview", "X-Capture": "ok",
                 "X-Click-Mode": "0", "X-Click-Status": ""})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_ZOOM), PFX + "shot_orca_zoom.png", "render",
                {"X-Page": "shot", "X-Agent": "orca", "X-Mode": "zoom", "X-Zoom-Center": "0.500,0.550",
                 "X-Zoom-Ratio": "2.20", "X-Click-Mode": "0", "X-Capture": "ok"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_ZOOM), None, "render",
                {"X-Page": "shot", "X-Agent": "orca", "X-Mode": "overview", "X-Click-Mode": "0"})
    all_ok &= ok
    ok, h = tap(400, 560, None, "render", {"X-Page": "shot", "X-Agent": "orca", "X-Mode": "zoom", "X-Zoom-Center": "0.667,0.869"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_CLICK), PFX + "shot_armed.png", "render",
                {"X-Page": "shot", "X-Agent": "orca", "X-Mode": "zoom", "X-Click-Mode": "1", "X-Click-Status": ""})
    all_ok &= ok
    ok, h = tap(300, 382, PFX + "shot_dryrun.png", "render",
                {"X-Page": "shot", "X-Mode": "zoom", "X-Click-Mode": "1", "X-Click-Status": "dry_run", "X-Click-Reason": "dry_run"}, dry_run=True)
    all_ok &= ok
    exp = expected_target(h)
    got = h.get("x-click-target", "")
    tgt_ok = exp is not None and got == f"{exp[0]},{exp[1]}"
    log(f"    dry_run target: header={got} recomputed(from X-Zoom-Box+X-Window-Rect)={exp} => {'PASS' if tgt_ok else 'FAIL'}")
    all_ok &= tgt_ok
    ok, h = tap(*center(v2_render.SHOT_CLICK), None, "render",
                {"X-Page": "shot", "X-Mode": "zoom", "X-Click-Mode": "0", "X-Click-Status": ""})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_CLICK), None, "render",
                {"X-Page": "shot", "X-Mode": "zoom", "X-Click-Mode": "1"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_REFRESH), PFX + "shot_orca_zoom_refresh.png", "render",
                {"X-Page": "shot", "X-Mode": "zoom", "X-Zoom-Center": "0.667,0.869", "X-Click-Mode": "0", "X-Capture": "ok"})
    all_ok &= ok
    ok, h = tap(300, 300, None, "render",
                {"X-Page": "shot", "X-Agent": "orca", "X-Mode": "overview", "X-Click-Mode": "0"})
    all_ok &= ok

    # ---- armed + white-margin tap in overview -> miss, disarmed, nothing clicked --
    ok, h = tap(*center(v2_render.SHOT_CLICK), None, "render", {"X-Mode": "overview", "X-Click-Mode": "1"})
    all_ok &= ok
    ok, h = tap(6, 60, PFX + "shot_miss.png", "render",
                {"X-Page": "shot", "X-Agent": "orca", "X-Mode": "overview", "X-Click-Mode": "0",
                 "X-Click-Status": "miss", "X-Click-Reason": "outside_image"})
    all_ok &= ok

    ok, h = tap(*center(v2_render.SHOT_BACK), None, "render", {"X-Page": "home"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.CARD_RECTS["orca"]), None, "render",
                {"X-Page": "shot", "X-Agent": "orca", "X-Mode": "overview", "X-Click-Mode": "0", "X-Zoom-Center": "0.500,0.550"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_BACK), None, "render", {"X-Page": "home"})
    all_ok &= ok

    # ---- DSH --------------------------------------------------------------------
    ok, h = tap(*center(v2_render.CARD_RECTS["dsh"]), PFX + "shot_dsh_overview.png", "render",
                {"X-Page": "shot", "X-Agent": "dsh", "X-Mode": "overview"})
    all_ok &= ok
    log(f"    dsh overview capture={h.get('x-capture')} window_rect={h.get('x-window-rect')}")
    ok, h = tap(*center(v2_render.SHOT_ZOOM), PFX + "shot_dsh_zoom.png", "render",
                {"X-Page": "shot", "X-Agent": "dsh", "X-Mode": "zoom", "X-Zoom-Center": "0.500,0.550"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_CLICK), None, "render", {"X-Agent": "dsh", "X-Mode": "zoom", "X-Click-Mode": "1"})
    all_ok &= ok
    ok, h = tap(420, 470, None, "render", {"X-Agent": "dsh", "X-Mode": "zoom", "X-Click-Mode": "1", "X-Click-Status": "dry_run"}, dry_run=True)
    all_ok &= ok
    exp = expected_target(h)
    got = h.get("x-click-target", "")
    tgt_ok = exp is not None and got == f"{exp[0]},{exp[1]}"
    log(f"    dsh dry_run target: header={got} recomputed={exp} capture={h.get('x-capture')} => {'PASS' if tgt_ok else 'FAIL'}")
    all_ok &= tgt_ok
    ok, h = tap(*center(v2_render.SHOT_CLICK), None, "render", {"X-Agent": "dsh", "X-Click-Mode": "0"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_BACK), None, "render", {"X-Page": "home"})
    all_ok &= ok

    # ---- Antigravity placeholder ---------------------------------------------------
    ok, h = tap(*center(v2_render.CARD_RECTS["antigravity"]), PFX + "shot_antigravity_overview.png", "render",
                {"X-Page": "shot", "X-Agent": "antigravity", "X-Mode": "overview", "X-Click-Mode": "0"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_CLICK), None, "render", {"X-Agent": "antigravity", "X-Click-Mode": "1"})
    all_ok &= ok
    ok, h = tap(300, 300, PFX + "shot_antigravity_miss.png", "render",
                {"X-Agent": "antigravity", "X-Click-Mode": "0", "X-Click-Status": "miss", "X-Click-Reason": "no_map"})
    all_ok &= ok
    ok, h = tap(*center(v2_render.SHOT_BACK), None, "render", {"X-Page": "home"})
    all_ok &= ok

    # ---- home buttons -----------------------------------------------------------------
    ok, h = tap(*center(v2_render.HOME_REFRESH), None, "render", {"X-Page": "home"})       # home [刷新]
    all_ok &= ok
    ok, h = tap(300, 30, None, "render", {"X-Page": "home"})                                # header: no hit
    all_ok &= ok
    ok, h = tap(*center(v2_render.HOME_EXIT), PFX + "bye.png", "exit")                      # home [退出]
    all_ok &= ok

    # ---- stateless /screenshot.png previews ------------------------------------------------
    code, h, _ = get("/screenshot.png?agent=orca&mode=overview", None)
    all_ok &= (code == 200 and h.get("x-mode") == "overview" and h.get("x-click-mode") == "0" and h.get("x-capture") == "ok")
    code, h, _ = get("/screenshot.png?agent=orca&mode=auto", None)
    all_ok &= (code == 200 and h.get("x-mode") == "overview")
    code, h, _ = get("/screenshot.png?agent=orca&mode=zoom&cx=0.3&cy=0.7", None)
    all_ok &= (code == 200 and h.get("x-mode") == "zoom" and h.get("x-zoom-center") == "0.300,0.700")
    code, h, _ = get("/screenshot.png?agent=orca&mode=overview&wake=0&batt=62&chg=1", None)
    all_ok &= (code == 200 and h.get("x-batt") == "62" and h.get("x-chg") == "1" and h.get("x-mode") == "overview")
    code, h, _ = get("/screenshot.png?agent=orca&mode=overview&wake=0", None)
    all_ok &= (code == 200 and h.get("x-batt") == "" and h.get("x-chg") == "")
    code, h, _ = get("/screenshot.png?agent=bogus", None)
    all_ok &= (code == 400)

    # ---- legacy endpoints -------------------------------------------------------------------
    for path in ("/health", "/status.json", "/dashboard.png?force=1"):
        code, h, _ = get(path, None)
        all_ok &= (code == 200)

    log(f"=== RESULT: {'ALL PASS' if all_ok else 'SOME FAILED'} ===")
    with open(os.path.join(OUT, PFX + "flow.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
