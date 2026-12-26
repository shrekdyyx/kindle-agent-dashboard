# -*- coding: utf-8 -*-
"""Server-side interactive session for the Kindle dashboard (v3).

The Kindle only sends `GET /tap?x=..&y=..`; all UI logic lives here:
  home page  : click a card -> screenshot page (portrait overview, 1x); opening a
                 card also marks that agent's "√ 刚完成" entries as seen
               click [刷新] -> re-collect + re-render home
               click [退出] -> X-Action: exit
  shot page  : 4-button bar [返回] [放大/还原] [点窗口/取消点] [刷新]  (y 716..796)
               click [返回]        -> home (shot state reset: overview, click_mode off)
               click [放大]/[还原] -> toggle overview <-> zoom
               click [点窗口]      -> toggle click-through (click_mode, single-shot arm)
               click [刷新]        -> recapture, keep mode+centre, disarm click_mode
               click main picture  -> read-only: overview->zoom at tapped point,
                                                   zoom->overview
                                      armed (click_mode): map tap -> screen pixel of the
                                                   captured window, synthesize ONE real
                                                   left click (v3_click), always return to
                                                   read-only, wait 0.55s, recapture.
  v3 background tracker (v3_tracker.TRACKER) records running -> completed transitions;
  build_cards() shows "√ 刚完成" with priority 待你处理 > √ 刚完成 > 运行中 > 空闲/未运行.
"""
from __future__ import annotations

import hashlib
import threading
import time
from datetime import datetime

import collectors
import v2_image
import v2_render
import v2_windows
import v3_click
import v3_tracker
from v2_render import (CARD_RECTS, HOME_EXIT, HOME_REFRESH, SHOT_BACK,
                       SHOT_CLICK, SHOT_MAIN_RECT, SHOT_MAIN_Y, SHOT_REFRESH,
                       SHOT_ZOOM)

AGENT_ORDER = ("orca", "dsh", "antigravity")
AGENT_LABELS = {"orca": "Orca", "dsh": "DSH", "antigravity": "Antigravity"}
MODE_CYCLE = ("overview", "zoom")
DEFAULT_MODE = "overview"
DEFAULT_CX = v2_image.DEFAULT_CX      # 0.50
DEFAULT_CY = v2_image.DEFAULT_CY      # 0.55
CLICK_SETTLE_S = 0.55                 # wait after the synthetic click before recapturing

TRACKER = v3_tracker.TRACKER


def _in_rect(rect, x, y) -> bool:
    return rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]


def _now() -> datetime:
    return datetime.now().astimezone()


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat(timespec="seconds")


def _etag(png: bytes) -> str:
    return hashlib.sha256(png).hexdigest()[:32]


# ---------------------------------------------------------------------------
# home cards built from the collector state (+ unseen "刚完成" completions)
# ---------------------------------------------------------------------------
def _recent_lines(recent: dict, agent: str) -> list[str]:
    entries = [e for e in (recent or {}).get(agent, []) if not e.get("seen")]
    entries.sort(key=lambda e: e.get("completed_at") or 0, reverse=True)
    out = []
    for e in entries[:2]:
        hm = e.get("completed_hm") or ""
        if not hm and e.get("completed_at"):
            hm = datetime.fromtimestamp(e["completed_at"]).strftime("%H:%M")
        out.append(f"√ 刚完成 {hm} · {e.get('title') or '任务'}")
    return out


def build_cards(state: dict, recent: dict | None = None) -> list[dict]:
    """recent: {agent: [entries]} of UNSEEN completions (newest first used).
    Priority per card: 待你处理 > √ 刚完成 > 运行中 > 空闲 / 未运行."""
    src = state.get("sources") or {}
    o = src.get("orca") or {}
    d = src.get("dsh") or {}
    a = src.get("antigravity") or {}
    cards: list[dict] = []

    # ---- Orca ---------------------------------------------------------------
    pending = list(o.get("needs_you") or [])
    blocked = list(o.get("blocked") or [])
    running = list(o.get("running") or [])
    pend_lines: list[str] = []
    for it in pending:
        pend_lines.append(f"[{it.get('bot', '?')}#{it.get('number', '?')}] {it.get('title') or '(未命名事项)'}")
    for b in blocked:
        who = b.get("conversation") or b.get("bot") or b.get("agent") or "Agent"
        pend_lines.append(f"[{who}] 待确认 · {b.get('prompt') or b.get('task_title') or '等待输入'}")
    run_lines: list[str] = []
    for r in running:
        who = r.get("conversation") or r.get("bot") or r.get("agent") or "Agent"
        run_lines.append(f"● {who} · {r.get('prompt') or r.get('last_message') or r.get('task_title') or '处理中'}")
    rec_lines = _recent_lines(recent, "orca")
    orca_dead = (o.get("status") in ("error", "offline")) or (
        bool(o.get("error")) and not (o.get("bots") or running or pending or blocked)
    )
    if orca_dead:
        cards.append({"key": "orca", "name": "Orca", "badge": "未运行", "lines": ["当前未运行"]})
    elif pend_lines:
        cards.append({"key": "orca", "name": "Orca", "badge": "待你处理",
                      "lines": (pend_lines + rec_lines + run_lines)[:2]})
    elif rec_lines:
        lines = (rec_lines + run_lines)[:2]
        cards.append({"key": "orca", "name": "Orca", "badge": "√ 刚完成", "lines": lines})
    elif run_lines:
        cards.append({"key": "orca", "name": "Orca", "badge": "运行中", "lines": run_lines[:2]})
    else:
        cards.append({"key": "orca", "name": "Orca", "badge": "空闲", "lines": ["当前空闲"]})

    # ---- DSH ------------------------------------------------------------------
    dsh_dead = d.get("status") == "error" or not d.get("app_running")
    if dsh_dead:
        cards.append({"key": "dsh", "name": "DSH", "badge": "未运行", "lines": ["当前未运行"]})
    else:
        act = [s for s in (d.get("sessions") or []) if s.get("running")]
        dsh_run = [f"● {s.get('title') or '(无标题会话)'} · {s.get('turns') or 0} 轮" for s in act]
        dsh_rec = _recent_lines(recent, "dsh")
        if dsh_rec:
            cards.append({"key": "dsh", "name": "DSH", "badge": "√ 刚完成", "lines": (dsh_rec + dsh_run)[:2]})
        elif dsh_run:
            cards.append({"key": "dsh", "name": "DSH", "badge": "运行中", "lines": dsh_run[:2]})
        else:
            cards.append({"key": "dsh", "name": "DSH", "badge": "空闲", "lines": ["当前空闲"]})

    # ---- Antigravity ----------------------------------------------------------
    mode = a.get("mode")
    if mode == "desktop" and a.get("status") != "error":
        act = [c for c in (a.get("conversations") or []) if c.get("state") == "running"]
        anti_run = [f"● {c.get('title') or '(无标题会话)'} · {c.get('steps') or 0} 步" for c in act]
        anti_rec = _recent_lines(recent, "antigravity")
        if anti_rec:
            cards.append({"key": "antigravity", "name": "Antigravity", "badge": "√ 刚完成",
                          "lines": (anti_rec + anti_run)[:2]})
        elif anti_run:
            cards.append({"key": "antigravity", "name": "Antigravity", "badge": "运行中", "lines": anti_run[:2]})
        else:
            cards.append({"key": "antigravity", "name": "Antigravity", "badge": "空闲", "lines": ["当前空闲"]})
    else:
        cli = int(a.get("cli_processes") or 0)
        lines = [f"桌面端未运行 · agy CLI 进程 {cli} 个"] if (mode == "cli" and cli > 0) else ["当前未运行"]
        cards.append({"key": "antigravity", "name": "Antigravity", "badge": "未运行", "lines": lines})
    return cards


# ---------------------------------------------------------------------------
# response builders (shared by /view, /tap and /screenshot.png)
# ---------------------------------------------------------------------------
def _battery_fields(battery) -> dict:
    """Normalised battery info for response headers: X-Batt / X-Chg (empty when unknown)."""
    if not battery or battery.get("pct") is None:
        return {"battery": None, "batt_str": "", "chg_str": ""}
    try:
        pct = max(0, min(100, int(battery["pct"])))
    except Exception:
        return {"battery": None, "batt_str": "", "chg_str": ""}
    chg = 1 if battery.get("chg") in (1, True, "1", "true", "on") else 0
    return {"battery": {"pct": pct, "chg": chg}, "batt_str": str(pct), "chg_str": str(chg)}


def _home_response(tap: str, battery: dict | None = None) -> dict:
    t0 = time.perf_counter()
    state = collectors.collect_all()               # serialised by collectors.COLLECT_LOCK
    TRACKER.process_snapshot(state)                # detect running -> completed right away
    t1 = time.perf_counter()
    now = _now()
    cards = build_cards(state, TRACKER.unseen_all())
    bf = _battery_fields(battery)
    png = v2_render.render_home(state.get("summary") or {}, cards, now, battery=bf["battery"])
    t2 = time.perf_counter()
    return {
        "png": png, "action": "render", "page": "home", "agent": "", "mode": "", "tap": tap,
        "state_hash": state.get("state_hash") or "", "rendered_at": _iso(now),
        "cards": cards,
        "capture": "none", "capture_method": "", "capture_ms": 0.0, "process_ms": 0.0,
        "collect_ms": round((t1 - t0) * 1000, 1), "render_ms": round((t2 - t1) * 1000, 1),
        "total_ms": round((t2 - t0) * 1000, 1), "png_bytes": len(png),
        "etag": _etag(png),
        "zoom_center": "", "zoom_ratio_str": "", "content_rect": None,
        "click_mode": False, "click_status": "", "click_target": "", "click_reason": "",
        "notice": None, "window_rect_str": "", "zoom_box_str": "", "click_map": None,
        "batt_str": bf["batt_str"], "chg_str": bf["chg_str"],
    }


def _shot_response(agent: str, mode: str, cx: float, cy: float, tap: str, *,
                   armed: bool = False, notice: str | None = None,
                   click_status: str = "", click_target: str = "", click_reason: str = "",
                   wake: bool = False, battery: dict | None = None) -> dict:
    t0 = time.perf_counter()
    mode = v2_image.normalize_mode(mode)
    cx, cy = v2_image.normalize_center(cx, cy)
    label = AGENT_LABELS.get(agent, agent)
    cap = v2_windows.get_capture(agent, wake=True) if wake else v2_windows.get_capture(agent)
    t1 = time.perf_counter()
    now = _now()
    placeholder = None
    meta = None
    img = None
    if cap.get("ok") and cap.get("image") is not None:
        img, meta = v2_image.eink_process(cap["image"], mode, agent, cx, cy)
    else:
        placeholder = {"big": cap.get("message") or f"{label} 截屏不可用", "sub": cap.get("detail") or ""}
    bf = _battery_fields(battery)
    png = v2_render.render_shot(label, mode, now, shot_img=img, meta=meta, placeholder=placeholder,
                                armed=bool(armed), notice=notice, battery=bf["battery"])
    t2 = time.perf_counter()

    # ---- complete click-through mapping metadata for this frame ----------------
    click_map = None
    win_rect_str = ""
    zoom_box_str = ""
    if meta and cap.get("window"):
        w = cap["window"]
        win_rect = [int(v) for v in w.get("rect") or []]
        if len(win_rect) == 4:
            win_rect_str = ",".join(str(v) for v in win_rect)
            click_map = {
                "agent": agent, "hwnd": int(w["hwnd"]), "pid": int(w["pid"]),
                "title": w.get("title") or "", "exe": w.get("exe") or "",
                "win_rect": win_rect, "src_size": list(meta["src_size"]), "mode": mode,
                "content_rect": list(meta["content_rect"]) if mode == "overview" else None,
                "zoom_box": list(meta["zoom_box"]) if (mode == "zoom" and meta.get("zoom_box")) else None,
            }
        if mode == "zoom" and meta.get("zoom_box"):
            zoom_box_str = ",".join(str(int(v)) for v in meta["zoom_box"])

    resp = {
        "png": png, "action": "render", "page": "shot", "agent": agent, "mode": mode, "tap": tap,
        "state_hash": "", "rendered_at": _iso(now),
        "capture": cap.get("reason") or "error", "capture_method": cap.get("method") or "",
        "capture_ms": round((t1 - t0) * 1000, 1),
        "process_ms": round((meta.get("process_ms") if meta else 0.0), 1),
        "collect_ms": 0.0, "render_ms": round((t2 - t1) * 1000, 1),
        "total_ms": round((t2 - t0) * 1000, 1), "png_bytes": len(png),
        "etag": _etag(png),
        # debugging / log detail (not sent as HTTP headers verbatim when non-ASCII)
        "placeholder": placeholder,
        "window": cap.get("window"),
        "info": meta,
        "message": cap.get("message") or "",
        # v4: window wake / foreground info (for logs, debugging and X-Wake)
        "wake": cap.get("wake"),
        "wake_action": (((cap.get("wake") or {}).get("action"))
                        or ((cap.get("wake") or {}).get("reason")) or ""),
        # v2.2 zoom bookkeeping
        "cx": round(cx, 3), "cy": round(cy, 3),
        "zoom_center": f"{cx:.3f},{cy:.3f}",
        "content_rect": (meta.get("content_rect") if meta else None),
        "zoom_box": (meta.get("zoom_box") if meta else None),
        # v3 click-through
        "click_mode": bool(armed), "click_status": click_status, "click_target": click_target,
        "click_reason": click_reason, "notice": notice,
        "window_rect_str": win_rect_str, "zoom_box_str": zoom_box_str, "click_map": click_map,
        "batt_str": bf["batt_str"], "chg_str": bf["chg_str"],
    }
    if meta:
        inv = "invert" if meta.get("inverted") else "normal"
        if mode == "zoom":
            extra = f"zoom{meta.get('zoom_ratio', 0):.2f}x"
            resp["zoom_ratio"] = meta.get("zoom_ratio")
            resp["zoom_ratio_str"] = f"{meta.get('zoom_ratio', 0):.2f}"
        else:
            extra = "contain"
            resp["zoom_ratio"] = None
            resp["zoom_ratio_str"] = "1.00"
        resp["capture_method"] = (resp["capture_method"] + f"+{inv}+{extra}").strip("+")
    else:
        resp["zoom_ratio"] = None
        resp["zoom_ratio_str"] = ""
    return resp


def _bye_response(tap: str) -> dict:
    t0 = time.perf_counter()
    now = _now()
    png = v2_render.render_bye(now)
    t1 = time.perf_counter()
    return {
        "png": png, "action": "exit", "page": "home", "agent": "", "mode": "", "tap": tap,
        "state_hash": "", "rendered_at": _iso(now),
        "capture": "none", "capture_method": "", "capture_ms": 0.0, "process_ms": 0.0,
        "collect_ms": 0.0, "render_ms": round((t1 - t0) * 1000, 1),
        "total_ms": round((t1 - t0) * 1000, 1), "png_bytes": len(png), "etag": _etag(png),
        "zoom_center": "", "zoom_ratio_str": "", "content_rect": None,
        "click_mode": False, "click_status": "", "click_target": "", "click_reason": "",
        "notice": None, "window_rect_str": "", "zoom_box_str": "", "click_map": None,
        "batt_str": "", "chg_str": "",
    }


# ---------------------------------------------------------------------------
# session state machine
# ---------------------------------------------------------------------------
class V2Session:
    def __init__(self):
        self._lock = threading.RLock()
        self.page = "home"
        self.agent: str | None = None
        # shot-page view state (valid while page == "shot")
        self.view_mode = DEFAULT_MODE          # "overview" | "zoom"
        self.cx = DEFAULT_CX
        self.cy = DEFAULT_CY
        self.overview_rect = None              # content_rect (ox, oy, nw, nh) of the overview just shown
        self.click_mode = False                # v3: touch-through armed (single-shot)
        self.click_map = None                  # v3: mapping metadata of the frame just shown
        # v3.1: last battery reading reported by the Kindle (None = never reported)
        self.batt: int | None = None
        self.chg: int | None = None
        self.tap_count = 0

    def update_battery(self, batt=None, chg=None) -> dict | None:
        """Store optional batt (0..100) / chg (0|1); missing params keep the last value."""
        with self._lock:
            if batt not in (None, ""):
                try:
                    b = int(str(batt).strip())
                    if 0 <= b <= 100:
                        self.batt = b
                except Exception:
                    pass
            if chg not in (None, ""):
                c = str(chg).strip().lower()
                if c in ("1", "true", "yes", "on"):
                    self.chg = 1
                elif c in ("0", "false", "no", "off"):
                    self.chg = 0
            return self.battery()

    def battery(self) -> dict | None:
        with self._lock:
            if self.batt is None:
                return None
            return {"pct": self.batt, "chg": 1 if self.chg == 1 else 0}

    def _reset_shot_state(self):
        self.view_mode = DEFAULT_MODE
        self.cx = DEFAULT_CX
        self.cy = DEFAULT_CY
        self.overview_rect = None
        self.click_mode = False
        self.click_map = None

    def snapshot(self) -> dict:
        with self._lock:
            return {"page": self.page, "agent": self.agent, "mode": self.view_mode,
                    "cx": round(self.cx, 3), "cy": round(self.cy, 3),
                    "click_mode": self.click_mode, "tap_count": self.tap_count}

    def _shot_action(self, tap: str, *, notice: str | None = None, click_status: str = "",
                     click_target: str = "", click_reason: str = "", wake: bool = False) -> dict:
        """Capture + render the shot page in the CURRENT state; keep mapping metadata."""
        resp = _shot_response(self.agent or "", self.view_mode, self.cx, self.cy, tap,
                              armed=self.click_mode, notice=notice, click_status=click_status,
                              click_target=click_target, click_reason=click_reason, wake=wake,
                              battery=self.battery())
        cr = resp.get("content_rect")
        if self.view_mode == "overview" and resp.get("capture") == "ok" and cr:
            self.overview_rect = list(cr)
        cm = resp.get("click_map")
        self.click_map = dict(cm) if (resp.get("capture") == "ok" and cm) else None
        return resp

    def _do_click(self, x: int, y: int, dry_run: bool, where: str) -> dict:
        """Armed picture tap: map -> real (or dry-run) click -> back to read-only -> recapture."""
        cm = self.click_map
        if cm is None:
            if not dry_run:
                self.click_mode = False
            return self._shot_action(f"{where} -> click-mode: no clickable window (disarmed)",
                                     notice="未命中窗口，未点击", click_status="miss", click_reason="no_map")
        res = v3_click.execute_click(cm, x, y, dry_run=dry_run)
        st = res.get("status") or "refused"
        reason = res.get("reason") or ""
        target = res.get("target") or ""
        notice = res.get("notice") or ""
        if not dry_run:
            self.click_mode = False            # single-shot arm: always back to read-only
        note = f"{where} -> touch-through {st}" + (f" [{reason}]" if reason else "") + (f" target={target}" if target else "")
        if st == "executed":
            time.sleep(CLICK_SETTLE_S)         # give the target app ~0.55 s to react, then recapture
        resp = self._shot_action(note, notice=notice, click_status=st, click_target=target, click_reason=reason)
        resp["click"] = {k: res.get(k) for k in ("status", "reason", "target", "screen_x", "screen_y", "dry_run",
                                                 "ms", "map", "cursor_old", "cursor_readback", "set_ok", "set_err")}
        return resp

    def view(self, batt=None, chg=None) -> dict:
        """/view[?batt=85&chg=0] : reset to the home page and render it immediately."""
        with self._lock:
            self.update_battery(batt, chg)
            self.page = "home"
            self.agent = None
            self._reset_shot_state()
            return _home_response("view", battery=self.battery())

    def tap(self, x: int, y: int, dry_run: bool = False, batt=None, chg=None) -> dict:
        """/tap?x=&y=[&dry_run=1][&batt=85&chg=0] : apply the tap, return the new frame."""
        with self._lock:
            self.update_battery(batt, chg)
            self.tap_count += 1
            where = f"x={x},y={y}"
            if self.page != "shot" or not self.agent:
                # ---------------- home page ----------------
                for key in AGENT_ORDER:
                    if _in_rect(CARD_RECTS[key], x, y):
                        self.page = "shot"
                        self.agent = key
                        self._reset_shot_state()      # every entry starts at overview (1x), read-only
                        cleared = TRACKER.mark_seen(key)   # owner opened the card -> "刚完成" seen
                        extra = f", cleared {cleared} completed" if cleared else ""
                        return self._shot_action(f"{where} -> open {key} (overview){extra}", wake=True)
                if _in_rect(HOME_EXIT, x, y):
                    self.page = "home"
                    self.agent = None
                    self._reset_shot_state()
                    return _bye_response(f"{where} -> exit")
                if _in_rect(HOME_REFRESH, x, y):
                    return _home_response(f"{where} -> refresh home", battery=self.battery())
                return _home_response(f"{where} -> home (no hit)", battery=self.battery())

            # ---------------- screenshot page ----------------
            agent = self.agent
            if _in_rect(SHOT_BACK, x, y):
                self.page = "home"
                self.agent = None
                self._reset_shot_state()
                return _home_response(f"{where} -> back home (overview, click_mode off)", battery=self.battery())
            if _in_rect(SHOT_ZOOM, x, y):
                if self.view_mode == "zoom":
                    self.view_mode = "overview"
                    self.cx, self.cy = DEFAULT_CX, DEFAULT_CY
                    return self._shot_action(f"{where} -> button restore-overview")
                self.view_mode = "zoom"
                self.cx, self.cy = DEFAULT_CX, DEFAULT_CY
                return self._shot_action(f"{where} -> button zoom-center @(0.500,0.550)")
            if _in_rect(SHOT_CLICK, x, y):
                self.click_mode = not self.click_mode
                return self._shot_action(f"{where} -> click-mode {'ON (armed)' if self.click_mode else 'OFF (read-only)'}")
            if _in_rect(SHOT_REFRESH, x, y):
                self.click_mode = False
                return self._shot_action(f"{where} -> refresh (keep {self.view_mode} center={self.cx:.3f},{self.cy:.3f}, click_mode off)", wake=True)
            if _in_rect(SHOT_MAIN_RECT, x, y):
                if self.click_mode:
                    return self._do_click(x, y, dry_run, where)
                if self.view_mode == "zoom":
                    self.view_mode = "overview"
                    self.cx, self.cy = DEFAULT_CX, DEFAULT_CY
                    return self._shot_action(f"{where} -> tap picture: restore overview")
                # overview -> zoom at the tapped point (reverse-map through the shown overview rect)
                ncx, ncy = v2_image.tap_to_normalized(self.overview_rect, x, y - SHOT_MAIN_Y)
                self.view_mode = "zoom"
                self.cx, self.cy = ncx, ncy
                return self._shot_action(f"{where} -> tap picture: zoom @({ncx:.3f},{ncy:.3f})")
            # header / separator / gaps: keep state, recapture current view
            return self._shot_action(f"{where} -> recapture ({self.view_mode})")

    def preview_screenshot(self, agent: str, mode: str | None = None, cx=None, cy=None,
                           wake: bool = True, batt=None, chg=None) -> dict:
        """/screenshot.png?agent=&mode=overview|zoom|auto&cx=&cy=&wake=1&batt=&chg= : stateless preview."""
        m = v2_image.normalize_mode(mode)
        ncx, ncy = v2_image.normalize_center(DEFAULT_CX if cx in (None, "") else cx,
                                             DEFAULT_CY if cy in (None, "") else cy)
        battery = None
        if batt not in (None, ""):
            try:
                bi = int(str(batt).strip())
                if 0 <= bi <= 100:
                    battery = {"pct": bi, "chg": 1 if str(chg or "0").strip().lower() in ("1", "true", "yes", "on") else 0}
            except Exception:
                battery = None
        return _shot_response(agent, m, ncx, ncy, f"preview mode={m} center=({ncx:.3f},{ncy:.3f})",
                              wake=wake, battery=battery)


SESSION = V2Session()


if __name__ == "__main__":
    import os
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    out_dir = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("TEMP", ".")
    os.makedirs(out_dir, exist_ok=True)
    r = SESSION.view()
    open(os.path.join(out_dir, "v3_home.png"), "wb").write(r["png"])
    print("home", {k: r[k] for k in ("total_ms", "collect_ms", "render_ms", "png_bytes")}, [(c["name"], c["badge"], c["lines"]) for c in r["cards"]])
    for ag in AGENT_ORDER:
        s = SESSION.tap((CARD_RECTS[ag][0] + CARD_RECTS[ag][2]) // 2, (CARD_RECTS[ag][1] + CARD_RECTS[ag][3]) // 2)
        open(os.path.join(out_dir, f"v3_{ag}_overview.png"), "wb").write(s["png"])
        print(ag, "overview", {k: s[k] for k in ("mode", "capture", "capture_method", "zoom_center", "total_ms", "png_bytes", "content_rect")})
        SESSION.tap((SHOT_BACK[0] + SHOT_BACK[2]) // 2, (SHOT_BACK[1] + SHOT_BACK[3]) // 2)
