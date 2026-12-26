# -*- coding: utf-8 -*-
"""Generate synthetic demo pages (docs/demo-home.png, docs/demo-shot.png).

All content drawn here is fake sample data; no real desktop capture, hostname,
IP address or personal session data is involved.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import v2_render  # noqa: E402
from render import font, text_at, WHITE, BLACK  # noqa: E402

OUT = os.path.join(ROOT, "docs")
os.makedirs(OUT, exist_ok=True)


def fake_window() -> Image.Image:
    """A synthetic 600x660 'application window' made of plain shapes and text."""
    img = Image.new("L", (600, 660), 244)
    d = ImageDraw.Draw(img)
    gen = ImageDraw.Draw(img)
    # title bar
    gen.rectangle([0, 0, 599, 46], fill=40)
    text_at(gen, 18, 12, "DEMO WINDOW · 合成示例画面", font(22, True), 255)
    # sidebar
    gen.rectangle([0, 46, 168, 659], fill=60)
    for i, label in enumerate(["示例会话 A", "示例会话 B", "示例会话 C", "示例会话 D"]):
        y = 78 + i * 58
        if i == 0:
            gen.rounded_rectangle([12, y - 10, 156, y + 34], radius=8, fill=120)
        text_at(gen, 22, y, label, font(18, False), 240)
    # main chat area
    text_at(gen, 190, 72, "示例任务：生成演示数据", font(26, True), 25)
    blocks = [
        ("这是一段合成的演示文本，用来展示截屏页的排版效果。", 142, 126),
        ("- 要点 1：全部内容均为虚构示例\n- 要点 2：不包含真实截图或个人信息\n- 要点 3：可安全用于公开文档", 222, 222),
        ("示例状态：完成 / 等待下一步确认", 392, 126),
    ]
    for txt, y, h in blocks:
        gen.rounded_rectangle([190, y, 570, y + h], radius=12, fill=255, outline=180, width=2)
        yy = y + 16
        for ln in txt.split("\n"):
            text_at(gen, 208, yy, ln, font(18, False), 35)
            yy += 30
    # input box
    gen.rounded_rectangle([190, 586, 570, 636], radius=12, fill=255, outline=170, width=2)
    text_at(gen, 208, 600, "输入消息…", font(18, False), 140)
    return img


def main() -> int:
    now = datetime(2026, 1, 1, 9, 41, 0)
    cards = [
        {"key": "orca", "name": "Orca", "badge": "待你处理",
         "lines": ["[Demo#1] 示例事项：整理发布说明", "● 示例会话 · 正在生成演示数据"]},
        {"key": "dsh", "name": "DSH", "badge": "√ 刚完成",
         "lines": ["√ 刚完成 09:41 · 示例任务：补充文档", "● 示例会话 · 3 轮"]},
        {"key": "antigravity", "name": "Antigravity", "badge": "运行中",
         "lines": ["● 示例会话 · 正在分析日志"]},
    ]
    demo_battery = {"pct": 82, "chg": 0}     # fake battery: 82%, not charging
    home = v2_render.render_home({"running_total": 1, "pending_total": 1}, cards, now,
                                 battery=demo_battery)
    shot = v2_render.render_shot("Orca", "overview", now, shot_img=fake_window(),
                                 meta={"content_rect": [0, 0, 600, 650], "inverted": False},
                                 battery=demo_battery)
    with open(os.path.join(OUT, "demo-home.png"), "wb") as f:
        f.write(home)
    with open(os.path.join(OUT, "demo-shot.png"), "wb") as f:
        f.write(shot)
    print("wrote docs/demo-home.png (%d bytes), docs/demo-shot.png (%d bytes)" % (len(home), len(shot)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
