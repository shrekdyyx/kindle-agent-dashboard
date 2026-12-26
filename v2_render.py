# -*- coding: utf-8 -*-
"""Render the v2 interactive pages (600x800, 8-bit grayscale PNG, 167 DPI).

Pages
  * home page : header + three big cards (Orca / DSH / Antigravity) + [刷新] [退出]
  * shot page : header + processed window capture (or placeholder) + [返回] [切换方向] [刷新]
  * bye page  : small "正在退出…" frame returned together with X-Action: exit

All geometry constants here are also used by v2_session for hit testing, so
drawing and tap regions can never drift apart.
"""
from __future__ import annotations

import io
import math
from datetime import datetime

from PIL import Image, ImageDraw

from render import BLACK, WHITE, W, H, fit, font, text_at, wrap_text

# ---------------------------------------------------------------------------
# geometry (x0, y0, x1, y1) inclusive pixel rectangles
# ---------------------------------------------------------------------------
HEADER_H_HOME = 64          # y 0..63
CARD_RECTS = {
    "orca": (16, 76, 584, 276),
    "dsh": (16, 290, 584, 490),
    "antigravity": (16, 504, 584, 704),
}
HOME_REFRESH = (16, 716, 292, 796)
HOME_EXIT = (308, 716, 584, 796)

SHOT_HEADER_H = 48          # y 0..47
SHOT_MAIN_Y = 52            # main area y 52..711 (600 x 660)
SHOT_MAIN_W, SHOT_MAIN_H = 600, 660
SHOT_MAIN_RECT = (0, SHOT_MAIN_Y, SHOT_MAIN_W - 1, SHOT_MAIN_Y + SHOT_MAIN_H - 1)   # tap target: whole picture area
# v3: four-button bottom bar (y 716..796, h 80, total width 600)
SHOT_BACK = (12, 716, 148, 796)        # [ 返回 ]
SHOT_ZOOM = (158, 716, 294, 796)       # [ 放大 ] / [ 还原 ]
SHOT_TOGGLE = SHOT_ZOOM                # backwards-compatible alias
SHOT_CLICK = (304, 716, 448, 796)      # [ 点窗口 ] / inverted [ 取消点 ]
SHOT_REFRESH = (458, 716, 588, 796)    # [ 刷新 ]

BADGE_STYLE = {"待你处理": "alert", "√ 刚完成": "completed", "运行中": "running", "空闲": "idle", "未运行": "off"}
# v2.2: portrait-only screenshot page with two view states
MODE_LABELS = {"overview": "1× 全览", "zoom": "2.2× 放大"}
MODE_CYCLE = ("overview", "zoom")
MODE_BUTTON = {"overview": "放大中央", "zoom": "还原全览"}

# v2.1 typography (owner: "字有点小" -> bigger text everywhere on home/shot chrome)
HOME_TITLE_SIZE = 32
HOME_NAME_SIZE = 42
HOME_BADGE_SIZE = 26
HOME_BADGE_H = 44
HOME_LINE_SIZE = 28          # summary data lines (bold)
HOME_LINE_PITCH = 41
SHOT_BUTTON_SIZE = 24
HOME_BUTTON_SIZE = 30

# internal separator lines that can occur between buttons inside the bottom bar
_SHADOW_FIXED = {}


# ---------------------------------------------------------------------------
# small primitives
# ---------------------------------------------------------------------------
def _to_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False, compress_level=7, dpi=(167, 167))
    return buf.getvalue()


def _text_h(fnt, sample="国Ag") -> int:
    l, t, r, b = fnt.getbbox(sample)
    return b - t


def _button(draw, rect, label, size=28, filled=False, radius=14, outline=3):
    x0, y0, x1, y1 = rect
    fill = BLACK if filled else WHITE
    fg = WHITE if filled else BLACK
    draw.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=fill, outline=BLACK, width=outline)
    f = font(size, True)
    th = _text_h(f, label)
    text_at(draw, (x0 + x1) / 2.0, y0 + ((y1 - y0) - th) / 2.0, label, f, fg, align="center")


def _badge(draw, x_right, y_top, label, style, h=HOME_BADGE_H):
    f = font(HOME_BADGE_SIZE, True)
    tw = f.getlength(label)
    pad = 16
    bw = int(math.ceil(tw)) + pad * 2
    x0 = int(x_right - bw)
    x1 = int(x_right)
    y1 = y_top + h
    if style == "alert":
        draw.rounded_rectangle([x0, y_top, x1, y1], radius=10, fill=BLACK, outline=BLACK, width=2)
        fg = WHITE
    elif style in ("running", "completed"):
        # 4px thick outline for "running" and "√ 刚完成"
        draw.rounded_rectangle([x0, y_top, x1, y1], radius=10, fill=WHITE, outline=BLACK, width=4)
        fg = BLACK
    else:  # idle / off -> thinner outline
        draw.rounded_rectangle([x0, y_top, x1, y1], radius=10, fill=WHITE, outline=BLACK, width=2)
        fg = BLACK
    th = _text_h(f, label)
    text_at(draw, (x0 + x1) / 2.0, y_top + (h - th) / 2.0, label, f, fg, align="center")
    return bw


# ---------------------------------------------------------------------------
# battery indicator (v3.1): icon + "85%" (+ suffix when charging), drawn right-
# aligned at x_right on a DARK header (white ink); <= 20% is shown inverted on a
# white pill (black ink) so low battery stands out.  Returns the block's left x.
# ---------------------------------------------------------------------------
def battery_block_width(pct, chg, text_size: int = 21, icon_w: int = 40, icon_h: int = 20) -> int:
    f = font(text_size, True)
    label = f"{int(pct)}%" + ("+" if chg else "")
    tw = int(math.ceil(f.getlength(label)))
    w = icon_w + 6 + tw
    if int(pct) <= 20:
        w += 10                                   # white pill padding (5 each side)
    return w


def _draw_battery(draw, x_right: int, y_center: float, pct, chg, *, text_size: int = 21,
                  icon_w: int = 40, icon_h: int = 20, on_dark: bool = True) -> int:
    """Draw [battery icon][85%[+]] so that its right edge is at x_right."""
    pct = max(0, min(100, int(pct)))
    low = pct <= 20
    label = f"{pct}%" + ("+" if chg else "")
    f = font(text_size, True)
    tw = int(math.ceil(f.getlength(label)))
    bw = icon_w + 6 + tw
    pad = 10 if low else 0
    x0 = int(x_right - bw - pad)
    ink = WHITE if on_dark else BLACK
    if low:
        # inverted white pill with black ink -> unmistakable on the dark header
        draw.rounded_rectangle([x0, y_center - 16, x_right, y_center + 16], radius=9, fill=WHITE)
        ink = BLACK
    cx = x0 + (pad // 2 if low else 0)
    top = int(round(y_center - icon_h / 2.0))
    body_w = icon_w - 4
    # outline body + terminal nub
    draw.rounded_rectangle([cx, top, cx + body_w, top + icon_h - 1], radius=3, outline=ink, width=2)
    draw.rectangle([cx + body_w + 1, top + 6, cx + body_w + 3, top + icon_h - 7], fill=ink)
    # charge fill (inner area 3px inset)
    inner_w = body_w - 8
    fill_w = int(round(inner_w * pct / 100.0))
    if pct > 0:
        fill_w = max(2, fill_w)
        draw.rectangle([cx + 4, top + 4, cx + 4 + fill_w - 1, top + icon_h - 5], fill=ink)
    # percentage text
    text_at(draw, cx + icon_w + 2, y_center - _text_h(f, label) / 2.0, label, f, ink)
    return x0


def _battery_of(battery) -> tuple[int, int] | None:
    """Normalise the session battery dict -> (pct, chg) or None when unknown."""
    if not battery:
        return None
    pct = battery.get("pct")
    if pct is None:
        return None
    try:
        pct = int(pct)
    except Exception:
        return None
    if pct < 0 or pct > 100:
        return None
    chg = 1 if battery.get("chg") in (1, True, "1", "true", "on") else 0
    return pct, chg


# ---------------------------------------------------------------------------
# home page
# ---------------------------------------------------------------------------
def render_home(summary: dict, cards: list[dict], now: datetime | None = None,
                battery: dict | None = None) -> bytes:
    now = now or datetime.now().astimezone()
    img = Image.new("L", (W, H), WHITE)
    d = ImageDraw.Draw(img)

    # ---- header: inverted black bar ----------------------------------------
    d.rectangle([0, 0, W - 1, HEADER_H_HOME - 1], fill=BLACK)
    f_title = font(HOME_TITLE_SIZE, True)
    title_h = _text_h(f_title, "AGENT 看板")
    text_at(d, 16, (HEADER_H_HOME - title_h) / 2.0, "AGENT 看板", f_title, WHITE)
    running = int(summary.get("running_total") or 0)
    pending = int(summary.get("pending_total") or 0)
    bat = _battery_of(battery)
    f_clk = font(23 if bat is not None else 25, True)
    clock = now.strftime("%H:%M:%S")
    clk_w = f_clk.getlength(clock)
    clock_x_right = 584
    text_at(d, clock_x_right, (HEADER_H_HOME - _text_h(f_clk, "00:00:00")) / 2.0, clock, f_clk, WHITE, align="right")
    if bat is not None:
        # compact stats + smaller battery block so the battery never squeezes the summary
        stats = f"{running} 运行·{pending} 待办"
        f_stats = font(20, True)
        left_limit = 16 + f_title.getlength("AGENT 看板") + 8
        right_limit = int(clock_x_right - clk_w - 6)
        pct, chg = bat
        bx_right = right_limit
        _draw_battery(d, bx_right, HEADER_H_HOME / 2.0, pct, chg, text_size=20, icon_w=36, icon_h=19, on_dark=True)
        right_limit = bx_right - battery_block_width(pct, chg, 20, 36, 19) - 6
    else:
        stats = f"{running} 运行 · {pending} 待办"
        f_stats = font(21, True)
        left_limit = 16 + f_title.getlength("AGENT 看板") + 12
        right_limit = clock_x_right - clk_w - 12
    stats_fit = fit(stats, f_stats, max(0, right_limit - left_limit))
    text_at(d, (left_limit + right_limit) / 2.0, (HEADER_H_HOME - _text_h(f_stats, "运行")) / 2.0,
            stats_fit, f_stats, WHITE, align="center")

    # ---- three cards --------------------------------------------------------
    for card in cards:
        key = card["key"]
        x0, y0, x1, y1 = CARD_RECTS[key]
        badge = card.get("badge") or "空闲"
        style = BADGE_STYLE.get(badge, "idle")
        bw = 5 if style == "alert" else (4 if style in ("running", "completed") else 2)
        d.rounded_rectangle([x0, y0, x1, y1], radius=16, fill=WHITE, outline=BLACK, width=bw)

        f_name = font(HOME_NAME_SIZE, True)
        f_badge = font(HOME_BADGE_SIZE, True)
        badge_w = int(math.ceil(f_badge.getlength(badge))) + 32
        text_at(d, x0 + 24, y0 + 17, card.get("name") or key, f_name, BLACK,
                max_w=(x1 - 20 - badge_w - 14) - (x0 + 24))
        _badge(d, x1 - 20, y0 + 17, badge, style)

        lines = [ln for ln in (card.get("lines") or []) if ln][:2]
        if not lines:
            lines = ["当前空闲"]
        line_y = y0 + 88
        for i, ln in enumerate(lines):
            if ln == "当前空闲":
                f_ln, y_off = font(34, False), 2
            elif ln == "当前未运行":
                f_ln, y_off = font(32, False), 2
            elif ln.startswith("桌面端未运行"):
                f_ln, y_off = font(26, False), 4
            elif ln.startswith("√"):
                f_ln, y_off = font(27, True), 0
            else:
                f_ln, y_off = font(HOME_LINE_SIZE, True), 0
            text_at(d, x0 + 24, line_y + y_off + i * HOME_LINE_PITCH, ln, f_ln, BLACK, max_w=(x1 - 24) - (x0 + 24))

        # bottom-right hint
        text_at(d, x1 - 22, y1 - 36, "点击看截屏 ›", font(21, False), BLACK, align="right")

    # ---- bottom buttons -----------------------------------------------------
    _button(d, HOME_REFRESH, "刷新", HOME_BUTTON_SIZE, filled=False)
    _button(d, HOME_EXIT, "退出", HOME_BUTTON_SIZE, filled=True)
    return _to_png(img)


# ---------------------------------------------------------------------------
# screenshot page
# ---------------------------------------------------------------------------
def render_shot(agent_label: str, mode: str, now: datetime | None = None, *,
                shot_img: Image.Image | None = None, meta: dict | None = None,
                placeholder: dict | None = None, armed: bool = False,
                notice: str | None = None, battery: dict | None = None) -> bytes:
    """Screenshot page (600x800, L).  v3 adds the click-through feedback header
    (armed=True or notice=<text> => inverted white header with a black pill) and
    the four-button bottom bar [返回] [放大/还原] [点窗口/取消点] [刷新].
    v3.1: normal header also shows the Kindle battery next to the clock."""
    now = now or datetime.now().astimezone()
    mode = "zoom" if mode == "zoom" else "overview"
    feedback = bool(armed or notice)
    img = Image.new("L", (W, H), WHITE)
    d = ImageDraw.Draw(img)

    # ---- header (0..47) -----------------------------------------------------
    clock = now.strftime("%H:%M:%S")
    f_clk = font(20, True)
    if not feedback:
        # normal black header: title + [battery] + mode chip + clock
        d.rectangle([0, 0, W - 1, SHOT_HEADER_H - 1], fill=BLACK)
        clk_w = f_clk.getlength(clock)
        clock_x_right = 586
        text_at(d, clock_x_right, 14, clock, f_clk, WHITE, align="right")
        chip_label = MODE_LABELS[mode]
        f_chip = font(19, True)
        chip_w = int(math.ceil(f_chip.getlength(chip_label))) + 18
        chip_h = 26
        right_edge = int(clock_x_right - clk_w - 14)
        bat = _battery_of(battery)
        if bat is not None:
            pct, chg = bat
            bx_right = right_edge
            _draw_battery(d, bx_right, SHOT_HEADER_H / 2.0, pct, chg, text_size=19, icon_w=36, icon_h=18, on_dark=True)
            right_edge = bx_right - battery_block_width(pct, chg, 19, 36, 18) - 10
        chip_x1 = right_edge
        chip_x0 = chip_x1 - chip_w
        chip_y0 = 11
        d.rounded_rectangle([chip_x0, chip_y0, chip_x1, chip_y0 + chip_h], radius=6, fill=WHITE)
        text_at(d, (chip_x0 + chip_x1) / 2.0, chip_y0 + (chip_h - _text_h(f_chip, chip_label)) / 2.0,
                chip_label, f_chip, BLACK, align="center")
        text_at(d, 14, 11, f"{agent_label} 实时截屏", font(24, True), WHITE, max_w=max(60, chip_x0 - 14 - 8))
    else:
        # feedback header: white background, agent label + black pill + clock
        pill_text = notice if notice else "触控回传：点目标生效"
        d.rectangle([0, 0, W - 1, SHOT_HEADER_H - 1], fill=WHITE)
        f_lab = font(26, True)
        f_pill = font(20, True)
        lab_w = int(math.ceil(f_lab.getlength(agent_label)))
        text_at(d, 14, (SHOT_HEADER_H - _text_h(f_lab, agent_label)) / 2.0 - 1, agent_label, f_lab, BLACK)
        clk_w = int(math.ceil(f_clk.getlength(clock)))
        text_at(d, 586, 14, clock, f_clk, BLACK, align="right")
        left = 14 + lab_w + 12
        right = 586 - clk_w - 12
        avail = right - left
        if avail > 60:
            txt = fit(pill_text, f_pill, avail - 22)
            tw = int(math.ceil(f_pill.getlength(txt)))
            pw = min(avail, tw + 22)
            px0 = int(left + (avail - pw) / 2.0)
            py0, ph = 9, 30
            d.rounded_rectangle([px0, py0, px0 + pw, py0 + ph - 1], radius=8, fill=BLACK)
            text_at(d, px0 + pw / 2.0, py0 + (ph - _text_h(f_pill, txt)) / 2.0, txt, f_pill, WHITE, align="center")
        # rule under the white header so it clearly separates from the picture area
        d.rectangle([0, SHOT_HEADER_H - 2, W - 1, SHOT_HEADER_H - 1], fill=BLACK)

    # separator above the main area: y 50..51
    d.rectangle([0, 50, W - 1, 51], fill=BLACK)

    # ---- main area: 600 x 660 at y 52..711 ----------------------------------
    if shot_img is not None:
        if shot_img.size != (SHOT_MAIN_W, SHOT_MAIN_H) or shot_img.mode != "L":
            shot_img = shot_img.convert("L").resize((SHOT_MAIN_W, SHOT_MAIN_H), Image.LANCZOS)
        img.paste(shot_img, (0, SHOT_MAIN_Y))
        if meta:
            cr = meta.get("content_rect") or [0, 0, SHOT_MAIN_W, SHOT_MAIN_H]
            if cr != [0, 0, SHOT_MAIN_W, SHOT_MAIN_H]:
                ox, oy, cw, ch = cr
                # thin frame around the fitted content so white margins stay readable
                top = max(SHOT_MAIN_Y, SHOT_MAIN_Y + oy - 1)
                bot = min(SHOT_MAIN_Y + SHOT_MAIN_H - 1, SHOT_MAIN_Y + oy + ch)
                d.rectangle([max(0, ox - 1), top, min(W - 1, ox + cw), bot], outline=BLACK, width=1)
    else:
        ph = placeholder or {"big": "截屏不可用", "sub": ""}
        big = ph.get("big") or "截屏不可用"
        sub = ph.get("sub") or ""
        f_big = font(36, True)
        f_sub = font(23, False)
        big_lines = wrap_text(big, f_big, 520, max_lines=2) or [big]
        sub_lines = wrap_text(sub, f_sub, 500, max_lines=3) if sub else []
        line_h_big, line_h_sub = 52, 36
        total = len(big_lines) * line_h_big + (18 if sub_lines else 0) + len(sub_lines) * line_h_sub
        cy = SHOT_MAIN_Y + (SHOT_MAIN_H - total) / 2.0 - 6
        for ln in big_lines:
            text_at(d, W / 2.0, cy, ln, f_big, BLACK, align="center")
            cy += line_h_big
        if sub_lines:
            cy += 18
            for ln in sub_lines:
                text_at(d, W / 2.0, cy, ln, f_sub, BLACK, align="center")
                cy += line_h_sub

    # separator under the main area: y 713..714
    d.rectangle([0, 713, W - 1, 714], fill=BLACK)

    # ---- bottom buttons (v3: 4 buttons) --------------------------------------
    _button(d, SHOT_BACK, "返回", 26, filled=False)
    _button(d, SHOT_ZOOM, "放大" if mode == "overview" else "还原", 26, filled=False)
    _button(d, SHOT_CLICK, "取消点" if armed else "点窗口", 25, filled=bool(armed))
    _button(d, SHOT_REFRESH, "刷新", 26, filled=False)
    return _to_png(img)


# ---------------------------------------------------------------------------
# goodbye frame (served with the X-Action: exit response)
# ---------------------------------------------------------------------------
def render_bye(now: datetime | None = None) -> bytes:
    """Exit notice shown on the Kindle while the framework restarts (v3.1 wording)."""
    img = Image.new("L", (W, H), WHITE)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W - 1, 63], fill=BLACK)
    text_at(d, 16, 15, "AGENT 看板", font(31, True), WHITE)
    # large framed notice in the middle of the screen
    d.rounded_rectangle([40, 270, 560, 520], radius=24, fill=WHITE, outline=BLACK, width=5)
    text_at(d, W / 2.0, 318, "正在退出看板", font(44, True), BLACK, align="center")
    # thin divider
    d.rectangle([90, 396, 510, 398], fill=BLACK)
    text_at(d, W / 2.0, 432, "恢复 Kindle 书架中（约 10~15 秒）…", font(24, False), BLACK, align="center", max_w=480)
    text_at(d, W / 2.0, 690, "请稍候，不要反复点击屏幕", font(20, False), BLACK, align="center")
    return _to_png(img)


if __name__ == "__main__":
    # tiny visual preview without touching the live apps
    demo_cards = [
        {"key": "orca", "name": "Orca", "badge": "待你处理",
         "lines": ["待办 [Demo#1] 示例任务：整理本季度文档", "运行 Agent · 示例看板：采集与出图服务"]},
        {"key": "dsh", "name": "DSH", "badge": "空闲", "lines": ["当前空闲"]},
        {"key": "antigravity", "name": "Antigravity", "badge": "未运行", "lines": ["当前未运行"]},
    ]
    out = render_home({"running_total": 1, "pending_total": 1}, demo_cards)
    import os
    import sys
    p = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.environ.get("TEMP", "."), "v2_home_demo.png")
    open(p, "wb").write(out)
    print("wrote", p, len(out))
