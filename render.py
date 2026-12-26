# -*- coding: utf-8 -*-
"""Render the Kindle KT2 dashboard (600x800, 8-bit grayscale PNG).

Design goals for a 167 PPI, no-backlight e-ink screen:
  * high contrast only: black text / white background, inverted black blocks for
    things that need attention (no light gray text, no small fonts)
  * bold Microsoft YaHei headings, regular YaHei secondary lines (>= 19 px)
  * fixed 600x800 canvas, every string is pixel-width-fitted so nothing overflows
"""
from __future__ import annotations

import io
import math
from datetime import datetime
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

W, H = 600, 800
BLACK, WHITE = 0, 255

FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"
FONT_FALLBACK = r"C:\Windows\Fonts\simhei.ttf"

# layout constants (tuned against msyh metrics, see README)
TOP_RULE_Y = 102
FOOTER_RULE_Y = 760
SECTIONS_BOTTOM = 756
SECTIONS_GAP = 8
CHIP_H = 32
SEC_RULE_H = 3
ROW_GAP = 4
PRIMARY_LINE = 26
SECONDARY_LINE = 23
ELLIPSIS = "…"


# ---------------------------------------------------------------------------
# font + text helpers
# ---------------------------------------------------------------------------
@lru_cache(maxsize=64)
def font(size: int, bold: bool = False):
    path = FONT_BOLD if bold else FONT_REG
    try:
        return ImageFont.truetype(path, size, index=0)
    except Exception:
        try:
            return ImageFont.truetype(FONT_FALLBACK, size)
        except Exception:
            return ImageFont.load_default()


def _bbox(fnt, s: str):
    return fnt.getbbox(s or "国")


def text_at(draw, x, y_top, s, fnt, fill=BLACK, align="left", max_w=None):
    """Draw text with its visual top at y_top. Returns (width, height)."""
    if s is None:
        s = ""
    if max_w is not None:
        s = fit(s, fnt, max_w)
    if not s:
        return 0, 0
    l, t, r, b = _bbox(fnt, s)
    w = fnt.getlength(s)
    h = b - t
    if align == "right":
        xx = x - w
    elif align == "center":
        xx = x - w / 2.0
    else:
        xx = x
    draw.text((round(xx - l), round(y_top - t)), s, font=fnt, fill=fill)
    return w, h


def fit(s, fnt, max_w):
    """Truncate s with an ellipsis so that its pixel width <= max_w."""
    if not s:
        return ""
    if max_w is None or fnt.getlength(s) <= max_w:
        return s
    if max_w <= fnt.getlength(ELLIPSIS):
        return ""
    lo, hi = 0, len(s)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fnt.getlength(s[:mid].rstrip() + ELLIPSIS) <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return (s[:lo].rstrip() + ELLIPSIS) if lo > 0 else ELLIPSIS


BREAK_AFTER = "：；，。、）)：;,!?！？"


def wrap_text(s, fnt, max_w, max_lines=2):
    """Width-aware wrap. Prefers breaking at spaces / after CJK punctuation so
    that Latin words like "Android" are not split in half."""
    s = " ".join((s or "").split())
    if not s:
        return []
    n = len(s)
    lines = []
    i = 0
    while i < n and len(lines) < max_lines:
        if fnt.getlength(s[i:]) <= max_w:
            lines.append(s[i:].rstrip())
            return lines
        if len(lines) == max_lines - 1:
            lines.append(fit(s[i:], fnt, max_w))
            return lines
        j = i
        while j < n and fnt.getlength(s[i:j + 1]) <= max_w:
            j += 1
        if j <= i:
            j = i + 1
        seg = s[i:j]
        cut = j
        # prefer a space break (keeps Latin words whole), else after punctuation
        k = seg.rfind(" ")
        if k > 0 and k >= len(seg) * 0.45:
            cut = i + k
        else:
            for k in range(len(seg) - 1, max(0, int(len(seg) * 0.45)) - 1, -1):
                if seg[k] in BREAK_AFTER:
                    cut = i + k + 1
                    break
        if cut <= i:
            cut = j
        lines.append(s[i:cut].rstrip())
        i = cut
        while i < n and s[i] == " ":
            i += 1
    return lines


# ---------------------------------------------------------------------------
# time formatting
# ---------------------------------------------------------------------------
def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s))
    except Exception:
        return None


def fmt_when(iso_str, now: datetime | None = None) -> str:
    dt = _parse_iso(iso_str)
    if dt is None:
        return "--:--"
    now = now or datetime.now().astimezone()
    try:
        if dt.tzinfo is None:
            dt = dt.astimezone()
        if dt.astimezone().date() == now.date():
            return dt.strftime("%H:%M")
        return dt.strftime("%m-%d %H:%M")
    except Exception:
        return dt.strftime("%m-%d %H:%M")


def quiet_minutes(iso_str, now: datetime | None = None) -> int:
    dt = _parse_iso(iso_str)
    if dt is None:
        return 0
    now = now or datetime.now().astimezone()
    try:
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return max(0, int((now - dt).total_seconds() // 60))
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# rows & headlines per source
# ---------------------------------------------------------------------------
def _orca_rows(o: dict):
    rows = []
    for it in o.get("needs_you") or []:
        pri = f"! [{it.get('bot', '?')}#{it.get('number', '?')}] {it.get('title') or '(未命名事项)'}"
        sec = "Needs you · " + (it.get("question") or "等你拍板")
        rows.append((pri, sec, "alert"))
    for b in o.get("blocked") or []:
        who = b.get("conversation") or b.get("bot") or b.get("agent") or "Agent"
        label = "等待确认" if b.get("state") == "blocked" else "等待输入"
        pri = f"! {who} · {label}"
        sec = b.get("prompt") or b.get("last_message") or b.get("task_title") or None
        rows.append((pri, sec, "alert"))
    for r in o.get("running") or []:
        who = r.get("conversation") or r.get("bot") or r.get("agent") or "Agent"
        ws = r.get("workspace") or ""
        pri = f"● {who} · 运行中"
        if ws and ws != who:
            pri += f" · {ws}"
        snippet = r.get("prompt") or r.get("last_message") or r.get("task_title") or ""
        rows.append((pri, snippet or None, "running"))
    if not rows:
        if o.get("status") == "error":
            rows.append(("! 采集失败 · 暂无数据", None, "alert"))
        else:
            rows.append(("● 无运行中任务", None, "normal"))
    return rows


def _dsh_rows(s: dict, now: datetime):
    rows = []
    for x in s.get("sessions") or []:
        st = x.get("state")
        when = fmt_when(x.get("last_active"), now)
        turns = x.get("turns") or 0
        title = x.get("title") or "(无标题会话)"
        if st == "running":
            rows.append(("● " + title, f"运行中 · {turns} 轮 · {when} 更新", "running"))
        elif st == "running_quiet":
            mins = quiet_minutes(x.get("last_active"), now)
            rows.append(("● " + title, f"运行中 · 已 {mins} 分钟无新输出 · {turns} 轮", "running"))
        elif st == "stalled":
            rows.append(("! " + title, f"未收尾(可能中断) · {turns} 轮 · {when}", "alert"))
        elif st == "unknown":
            rows.append(("? " + title, "会话文件正在写入", "normal"))
        else:
            reason = x.get("last_reason")
            if reason in ("aborted", "error"):
                sec = f"已结束({reason}) · {turns} 轮 · {when}"
            else:
                sec = f"空闲 · {turns} 轮 · {when}"
            rows.append(("· " + title, sec, "normal"))
    if not rows:
        rows.append(("! 采集失败 · 无会话数据" if s.get("status") == "error" else "无会话记录", None,
                     "alert" if s.get("status") == "error" else "normal"))
    return rows


def _anti_rows(a: dict, now: datetime):
    rows = []
    convs = a.get("conversations") or []
    if a.get("mode") == "desktop":
        txt = "● 桌面端运行中"
        if a.get("language_server_running"):
            txt += " · 语言服务在线"
        rows.append((txt, None, "running"))
    else:
        cli = int(a.get("cli_processes") or 0)
        if cli > 0:
            sec = "桌面端未运行"
            if a.get("last_active"):
                sec += f" · 历史最后活跃 {fmt_when(a.get('last_active'), now)}"
            rows.append((f"● agy CLI 运行中 · {cli} 个进程", sec, "running"))
        else:
            sec = f"最后活跃 {fmt_when(a.get('last_active'), now)}" if a.get("last_active") else None
            rows.append(("○ 桌面端与 CLI 均未运行", sec, "normal"))
    labels = {"running": "运行中", "idle": "空闲", "waiting": "等待中", "error": "出错",
              "stale_running": "运行中(久未更新)", "unknown": "状态未知"}
    for c in convs[:4]:
        st = c.get("state")
        mark = "● " if st == "running" else ("! " if st in ("waiting", "error", "stale_running") else "· ")
        when = fmt_when(c.get("last_active"), now)
        src = "IDE" if c.get("source") == "IDE" else "CLI"
        rows.append((mark + (c.get("title") or "(无标题会话)"),
                     f"{labels.get(st, st)} · {when} · {src}",
                     "running" if st == "running" else ("alert" if mark == "! " else "normal")))
    if not convs:
        rows.append(("! 采集失败 · 无会话数据" if a.get("status") == "error" else "无历史会话记录", None,
                     "alert" if a.get("status") == "error" else "normal"))
    return rows


def _orca_headline(o: dict) -> str:
    running = len(o.get("running") or [])
    pending = len(o.get("needs_you") or []) + len(o.get("blocked") or [])
    bots = len(o.get("bots") or [])
    st = o.get("status")
    if st == "online":
        return f"● 在线 · Bot {bots} · 运行 {running} · 待办 {pending}"
    if st == "degraded":
        return f"▲ 部分异常 · 运行 {running} · 待办 {pending}"
    if st == "offline":
        return "○ 离线"
    return "× 采集失败"


def _dsh_headline(s: dict) -> str:
    n = len(s.get("sessions") or [])
    total = s.get("session_total") or n
    st = s.get("status")
    if st == "online":
        return f"● 在线 · 运行 {s.get('running_count', 0)} · 会话 {total}"
    if st == "degraded":
        return f"▲ 部分异常 · 运行 {s.get('running_count', 0)}"
    if st == "offline":
        return f"○ 未运行 · 历史会话 {total}"
    return "× 采集失败"


def _anti_headline(a: dict) -> str:
    n = len(a.get("conversations") or [])
    mode = a.get("mode")
    st = a.get("status")
    if st == "error":
        return "× 采集失败"
    if mode == "desktop":
        tail = " · 部分异常" if st == "degraded" else ""
        return f"● 在线 · 运行 {a.get('running_count', 0)} · 会话 {n}{tail}"
    if mode == "cli":
        return f"● CLI 运行中 {a.get('cli_processes', 0)} 进程 · 桌面端未运行"
    return f"○ 未运行 · 历史会话 {n}"


def _alert_lines(state: dict):
    a = state.get("alerts") or {}
    ny = a.get("needs_you") or []
    bl = a.get("blocked_agents") or []
    es = a.get("errors") or []
    lines = []
    if ny or bl:
        parts = []
        for it in ny:
            parts.append(f"[{it.get('bot', '?')}#{it.get('number', '?')}] {it.get('title') or '(未命名事项)'}")
        for b in bl:
            parts.append(f"[{b.get('bot') or 'Agent'}] {b.get('label') or '等待确认'}")
        lines.append(wrap_text(f"▲ 待你处理 {len(parts)} 项：" + "；".join(parts), font(22, True), 538, max_lines=2))
    if es:
        lines.append(wrap_text("采集异常：" + "；".join(es), font(22, True), 538, max_lines=1))
    out = []
    for group in lines:
        out.extend(group)
    return out[:3]


# ---------------------------------------------------------------------------
# drawing primitives
# ---------------------------------------------------------------------------
def _chip(draw, x, y, label, fnt, filled=True, h=CHIP_H, pad=12):
    w = fnt.getlength(label)
    box_w = int(math.ceil(w)) + pad * 2
    _, th = _bbox(fnt, label)[2] - _bbox(fnt, label)[1], None
    l, t, r, b = _bbox(fnt, label)
    th = b - t
    if filled:
        draw.rectangle([x, y, x + box_w - 1, y + h - 1], fill=BLACK)
        text_at(draw, x + pad, y + (h - th) / 2.0, label, fnt, WHITE)
    else:
        draw.rectangle([x, y, x + box_w - 1, y + h - 1], fill=WHITE, outline=BLACK, width=2)
        text_at(draw, x + pad, y + (h - th) / 2.0, label, fnt, BLACK)
    return box_w


def _draw_section(draw, label, headline, rows, y, h, x0=14, x1=586):
    # --- header: inverted label chip + right-aligned status -----------------
    lf = font(23, True)
    label = fit(label, lf, 190)
    lw = lf.getlength(label)
    chip_w = int(math.ceil(lw)) + 18
    draw.rectangle([x0, y, x0 + chip_w - 1, y + CHIP_H - 1], fill=BLACK)
    l, t, r, b = _bbox(lf, label)
    text_at(draw, x0 + 9, y + (CHIP_H - (b - t)) / 2.0, label, lf, WHITE)

    sf = font(20, True)
    status_max = x1 - (x0 + chip_w + 10)
    text_at(draw, x1, y + 4, headline, sf, BLACK, align="right", max_w=status_max)

    # --- rule under header ---------------------------------------------------
    ry = y + CHIP_H + 4
    draw.rectangle([x0, ry, x1, ry + SEC_RULE_H - 1], fill=BLACK)

    # --- rows ----------------------------------------------------------------
    cy = ry + SEC_RULE_H + 5
    limit = y + h - 2
    pf, sfnt = font(22, True), font(19, False)
    rendered = 0
    hidden = 0
    for idx, (pri, sec, kind) in enumerate(rows):
        row_h = PRIMARY_LINE + (SECONDARY_LINE if sec else 0)
        show_sec = sec
        if cy + row_h > limit:
            # squeeze a running row to its primary line before giving up on it
            if sec and kind == "running" and cy + PRIMARY_LINE <= limit:
                row_h = PRIMARY_LINE
                show_sec = None
            else:
                hidden = len(rows) - idx
                break
        xx = x0
        show = pri or ""
        if kind == "alert" and show.startswith("!"):
            # inverted "!" badge makes pending rows pop on e-ink
            bh = 21
            draw.rectangle([x0, cy + 1, x0 + bh - 1, cy + 1 + bh - 1], fill=BLACK)
            bf = font(19, True)
            l, t, r, b = _bbox(bf, "!")
            text_at(draw, x0 + bh / 2.0, cy + 1 + (bh - (b - t)) / 2.0, "!", bf, WHITE, align="center")
            show = show[1:].lstrip()
            xx = x0 + bh + 8
        text_at(draw, xx, cy, show, pf, BLACK, max_w=x1 - xx)
        if show_sec:
            text_at(draw, x0, cy + PRIMARY_LINE, show_sec, sfnt, BLACK, max_w=x1 - x0)
        rendered += 1
        if idx < len(rows) - 1:
            sy = cy + row_h + 1
            draw.line([(x0, sy), (x1, sy)], fill=BLACK, width=1)
        cy += row_h + ROW_GAP
    if hidden:
        nf = font(18, False)
        note = f"另有 {hidden} 项未显示"
        if cy + 18 <= limit + 2:
            text_at(draw, x1, min(cy + 1, limit - 18), note, nf, BLACK, align="right")
    return rendered


# ---------------------------------------------------------------------------
# main renderer
# ---------------------------------------------------------------------------
def render_image(state: dict, now: datetime | None = None) -> Image.Image:
    now = now or datetime.now().astimezone()
    img = Image.new("L", (W, H), WHITE)
    d = ImageDraw.Draw(img)

    # ---------------- top bar ------------------------------------------------
    text_at(d, 16, 12, "AGENT 看板", font(38, True), BLACK)
    text_at(d, 584, 20, now.strftime("%H:%M:%S"), font(26, True), BLACK, align="right")

    summary = state.get("summary") or {}
    running = int(summary.get("running_total") or 0)
    pending = int(summary.get("pending_total") or 0)
    errors = len(((state.get("alerts") or {}).get("errors")) or [])
    online = int(summary.get("online_sources") or 0)

    cf = font(22, True)
    cx = 16
    cy_chip = 62
    cx += _chip(d, cx, cy_chip, f"运行中 {running}", cf, filled=True) + 8
    cx += _chip(d, cx, cy_chip, f"待处理 {pending}", cf, filled=(pending > 0)) + 8
    if errors:
        cx += _chip(d, cx, cy_chip, f"异常 {errors}", cf, filled=True) + 8
    text_at(d, 584, 68, f"数据源 {online}/3", font(20, True), BLACK, align="right")

    # full-width rule under the top bar
    d.rectangle([0, TOP_RULE_Y, W - 1, TOP_RULE_Y + 3], fill=BLACK)

    # ---------------- alert bar (only when needed) ---------------------------
    y = TOP_RULE_Y + 4 + 8
    alert_lines = _alert_lines(state)
    if alert_lines:
        pad = 8
        lh = 29
        ah = pad * 2 + lh * len(alert_lines) - 3
        d.rectangle([12, y, 588, y + ah], fill=BLACK)
        af = font(22, True)
        for i, ln in enumerate(alert_lines):
            text_at(d, 26, y + pad + i * lh, ln, af, WHITE, max_w=548)
        y += ah + 11

    # ---------------- three sections -----------------------------------------
    sec_top = y
    sec_h = (SECTIONS_BOTTOM - sec_top - 2 * SECTIONS_GAP) // 3

    src = state.get("sources") or {}
    orca = src.get("orca") or {}
    dsh = src.get("dsh") or {}
    anti = src.get("antigravity") or {}

    sections = [
        ("Orca", _orca_headline(orca), _orca_rows(orca)),
        ("DSH", _dsh_headline(dsh), _dsh_rows(dsh, now)),
        ("Antigravity", _anti_headline(anti), _anti_rows(anti, now)),
    ]
    for i, (label, head, rows) in enumerate(sections):
        sy = sec_top + i * (sec_h + SECTIONS_GAP)
        _draw_section(d, label, head, rows, sy, sec_h)

    # ---------------- footer --------------------------------------------------
    d.line([(0, FOOTER_RULE_Y), (W - 1, FOOTER_RULE_Y + 1)], fill=BLACK, width=2)
    text_at(d, W // 2, 769, "点击屏幕刷新", font(21, True), BLACK, align="center")
    return img


def render_png(state: dict, now: datetime | None = None) -> bytes:
    img = render_image(state, now)
    buf = io.BytesIO()
    # 167 PPI matches the Kindle KT2 panel; written as a PNG pHYs chunk.
    img.save(buf, format="PNG", optimize=False, compress_level=7, dpi=(167, 167))
    return buf.getvalue()


if __name__ == "__main__":
    import json
    import sys

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    src = sys.argv[1] if len(sys.argv) > 1 else None
    out = sys.argv[2] if len(sys.argv) > 2 else "preview.png"
    if src:
        with open(src, "r", encoding="utf-8") as f:
            st = json.load(f)
    else:
        st = {"summary": {"running_total": 1, "pending_total": 1, "online_sources": 2},
              "alerts": {"needs_you": [{"bot": "A", "number": 6, "title": "示例待处理事项标题"}], "errors": []},
              "sources": {"orca": {}, "dsh": {}, "antigravity": {}}}
    png = render_png(st)
    with open(out, "wb") as f:
        f.write(png)
    print(f"wrote {out} ({len(png)} bytes)")
