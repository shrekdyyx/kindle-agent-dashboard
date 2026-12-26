# -*- coding: utf-8 -*-
"""v4 live acceptance: clicking an Agent card (or [刷新] / preview) wakes the
target window (restore if minimized, foreground if covered) before capturing.

Talks to the live service on 127.0.0.1:8765 and drives real Win32 windows.
Writes evidence/v4_wake_*.png and evidence/v4_wake_test.txt.
"""
from __future__ import annotations

import io
import json
import os
import sys
import time
import urllib.request

from PIL import Image

import v2_render
import v2_windows
import v3_click

BASE = os.environ.get("KINDLE_BASE", "http://127.0.0.1:8765")
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "evidence")
LOG_PATH = os.path.join(OUT, "v4_wake_test.txt")
user32 = v2_windows.user32

SW_MINIMIZE = 6
SW_RESTORE = 9
results: list[tuple[bool, str]] = []


def log(msg: str = ""):
    print(msg)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(msg + "\n")


def check(cond, msg):
    ok = bool(cond)
    results.append((ok, msg))
    log(("PASS  " if ok else "FAIL  ") + msg)
    return ok


def get(path: str, timeout=15):
    t0 = time.perf_counter()
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        body = r.read()
        return r.status, {k.lower(): v for k, v in r.headers.items()}, body, (time.perf_counter() - t0) * 1000


def center(rect):
    return (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2


def fg_is(hwnd) -> bool:
    return bool(v3_click._foreground_is(hwnd))


def save_png(name: str, body: bytes) -> tuple[int, int, str]:
    im = Image.open(io.BytesIO(body))
    with open(os.path.join(OUT, name), "wb") as f:
        f.write(body)
    return im.size[0], im.size[1], im.mode


def main():
    os.makedirs(OUT, exist_ok=True)
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        f.write("")
    log("=== v4 wake before capture test @ %s ===" % time.strftime("%Y-%m-%d %H:%M:%S %z"))

    # ---- pick a live target agent + another window to cover it ----------------
    target = None
    for ag in ("dsh", "orca", "antigravity"):
        res = v2_windows.find_window(ag)
        w = res.get("window") or res.get("best_candidate")
        if w:
            target, tw = ag, w
            break
    check(target is not None, f"found a live agent window to test: {target}")
    if target is None:
        return 1
    hwnd = int(tw["hwnd"])
    label = v2_windows.RULES[target]["label"]
    log(f"target agent={target} label={label} hwnd={hwnd:#x} title={tw['title'][:60]!r} rect={tw['rect']}")

    # a real other agent window used as the foreground cover.  (Deliberately not an
    # in-process Tk window: its message loop would be blocked while we wait on HTTP,
    # which makes AttachThreadInput wait on it and distorts the timing.)
    cover_hwnd = None
    for ag in ("orca", "antigravity", "dsh"):
        if ag == target:
            continue
        res = v2_windows.find_window(ag)
        w = res.get("window") or res.get("best_candidate")
        if w:
            cover_hwnd = int(w["hwnd"])
            break
    check(cover_hwnd is not None, "found another live agent window to act as the foreground cover")
    if cover_hwnd is None:
        return 1

    # ---- health ---------------------------------------------------------------
    st, hd, body, _ = get("/health")
    check(st == 200 and json.loads(body).get("ok") is True, f"/health -> {st} ok")

    # ---- 1. minimized window + card click -> restore + foreground + capture ----
    get("/view")
    user32.ShowWindow(hwnd, SW_MINIMIZE)
    time.sleep(0.45)
    check(bool(user32.IsIconic(hwnd)) is True, "stage: target window is minimized (IsIconic=True) before card click")
    cx, cy = center(v2_render.CARD_RECTS[target])
    st, hd, body, ms = get(f"/tap?x={cx}&y={cy}")
    size = save_png("v4_wake_restore.png", body)
    log(f"  card tap ({cx},{cy}) -> HTTP {st} in {ms:.0f}ms; X-Page={hd.get('x-page')} X-Agent={hd.get('x-agent')} "
        f"X-Capture={hd.get('x-capture')} X-Wake={hd.get('x-wake')} method={hd.get('x-capture-method')} size={size}")
    check(st == 200 and hd.get("x-page") == "shot" and hd.get("x-agent") == target, "card tap opened the target shot page")
    check(bool(user32.IsIconic(hwnd)) is False, "target window was restored (IsIconic=False) before capture")
    check(fg_is(hwnd) is True, "target window is now the foreground window")
    check("restore" in (hd.get("x-wake") or ""), f"X-Wake reports restore: {hd.get('x-wake')!r}")
    check(hd.get("x-capture") == "ok" and size[:2] == (600, 800) and size[2] == "L",
          f"minimized card now captures a real frame: X-Capture=ok png={size}")

    # ---- 2. covered/background window + card click -> foreground + capture -----
    get("/view")
    user32.ShowWindow(cover_hwnd, SW_RESTORE)
    v3_click._bring_to_front(cover_hwnd)
    time.sleep(0.25)
    v3_click._bring_to_front(cover_hwnd)
    time.sleep(0.25)
    if fg_is(cover_hwnd) is False and bool(user32.IsIconic(hwnd)) is True:
        # target is still minimized from the previous step: restoring the cover alone may not focus it
        let_wake = v2_windows.wake_window(target)
        log(f"  helper: target restored to be the cover's underlay ({let_wake})")
    check(fg_is(cover_hwnd) is True and fg_is(hwnd) is False, "stage: cover window is foreground, target is covered/background")
    cx, cy = center(v2_render.CARD_RECTS[target])
    st, hd, body, ms = get(f"/tap?x={cx}&y={cy}")
    size = save_png("v4_wake_foreground.png", body)
    log(f"  covered card tap ({cx},{cy}) -> HTTP {st} in {ms:.0f}ms; X-Capture={hd.get('x-capture')} "
        f"X-Wake={hd.get('x-wake')} size={size}")
    check(st == 200 and hd.get("x-page") == "shot" and hd.get("x-agent") == target, "covered card tap opened shot page")
    check(fg_is(hwnd) is True, "covered target window was brought to foreground")
    check(hd.get("x-capture") == "ok" and "foreground" in (hd.get("x-wake") or "") and size[:2] == (600, 800),
          f"covered card captures the full frame after foregrounding: X-Wake={hd.get('x-wake')!r} png={size}")

    # ---- 3. shot page [刷新] with target covered -> foreground + capture -------
    v3_click._bring_to_front(cover_hwnd)
    time.sleep(0.25)
    check(fg_is(cover_hwnd) is True and fg_is(hwnd) is False, "stage: cover window foreground again, target covered")
    rx, ry = center(v2_render.SHOT_REFRESH)
    st, hd, body, ms = get(f"/tap?x={rx}&y={ry}")
    size = save_png("v4_wake_refresh.png", body)
    log(f"  refresh tap ({rx},{ry}) -> HTTP {st} in {ms:.0f}ms; X-Page={hd.get('x-page')} X-Capture={hd.get('x-capture')} "
        f"X-Wake={hd.get('x-wake')} size={size}")
    check(st == 200 and hd.get("x-page") == "shot" and hd.get("x-agent") == target, "[刷新] stays on the target shot page")
    check(fg_is(hwnd) is True and "foreground" in (hd.get("x-wake") or ""),
          f"[刷新] foregrounds the covered target window: X-Wake={hd.get('x-wake')!r}")
    check(hd.get("x-capture") == "ok" and size[:2] == (600, 800), f"[刷新] returns a real captured frame: png={size}")

    # ---- 4. preview endpoint /screenshot.png?agent=..&wake=1 / wake=0 ----------
    user32.ShowWindow(hwnd, SW_MINIMIZE)
    time.sleep(0.4)
    st, hd, body, ms = get(f"/screenshot.png?agent={target}")
    size = save_png("v4_wake_preview.png", body)
    log(f"  preview wake=1 -> HTTP {st} X-Capture={hd.get('x-capture')} X-Wake={hd.get('x-wake')} size={size}")
    check(st == 200 and bool(user32.IsIconic(hwnd)) is False and fg_is(hwnd) is True,
          "preview /screenshot.png wakes (restores + foregrounds) the target by default")
    check(hd.get("x-capture") == "ok" and size[:2] == (600, 800), f"preview after wake captures a real frame: png={size}")

    # wake=0: do not wake; minimized window stays minimized and returns minimized placeholder
    user32.ShowWindow(hwnd, SW_MINIMIZE)
    time.sleep(0.4)
    st, hd, body, ms = get(f"/screenshot.png?agent={target}&wake=0")
    size0 = save_png("v4_wake_preview_nowake.png", body)
    log(f"  preview wake=0 -> HTTP {st} X-Capture={hd.get('x-capture')} X-Wake={hd.get('x-wake')!r} size={size0}")
    check(st == 200 and bool(user32.IsIconic(hwnd)) is True and hd.get("x-wake") == "" and hd.get("x-capture") == "minimized",
          "preview wake=0 leaves the minimized window untouched (capture=minimized placeholder)")
    user32.ShowWindow(hwnd, SW_RESTORE)
    time.sleep(0.15)

    # ---- 5. graceful skip when the agent has no window -------------------------
    missing = None
    for ag in ("antigravity", "dsh", "orca"):
        if ag == target:
            continue
        res = v2_windows.find_window(ag)
        if (res.get("window") or res.get("best_candidate")) is None:
            missing = ag
            break
    if missing:
        get("/view")
        cx, cy = center(v2_render.CARD_RECTS[missing])
        st, hd, body, ms = get(f"/tap?x={cx}&y={cy}")
        size = save_png(f"v4_wake_skip_{missing}.png", body)
        log(f"  missing agent={missing} card tap -> HTTP {st} X-Agent={hd.get('x-agent')} X-Capture={hd.get('x-capture')} "
            f"X-Wake={hd.get('x-wake')!r} size={size}")
        check(st == 200 and hd.get("x-agent") == missing and size[:2] == (600, 800),
              f"agent without a window ({missing}) is skipped gracefully (HTTP 200 placeholder PNG)")
        check(hd.get("x-capture") != "ok" and hd.get("x-wake") != "", "no-window wake reports its reason and does not crash")
    else:
        log("  (all three agents have windows; skip the no-window placeholder case)")

    # ---- 6. desktop left tidy: back to home; target restored & foreground ------
    get("/view")
    try:
        if bool(user32.IsIconic(hwnd)):
            user32.ShowWindow(hwnd, SW_RESTORE)
        v3_click._bring_to_front(hwnd)
    except Exception:
        pass

    passed = sum(1 for ok, _ in results if ok)
    log(f"RESULT: {'ALL PASS' if passed == len(results) else 'FAILURES'} ({passed}/{len(results)})")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
