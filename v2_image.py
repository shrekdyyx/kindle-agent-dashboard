# -*- coding: utf-8 -*-
"""E-ink adaptive image processing for the Kindle screenshot page (v2.2).

v2.2: the screenshot page is PORTRAIT ONLY (no 90-degree rotation any more).
Two view states, both keeping the window upright:

  overview (1x, default, header "1× 全览"):
      whole window, upright, CONTAIN inside 600x660, centred on white + thin frame.
  zoom (~2.2x, header "2.2× 放大"):
      crop a 600:660-shaped region of the source window around the normalised
      centre (cx, cy) (default 0.50, 0.55 = lower-middle conversation area),
      clamped to the image bounds (never any white border), and scale it to
      FILL 600x660.  Target factor is 2.2x the overview scale; when the
      overview would shrink the window below 1:1, zoom prioritises native
      sharpness (never below 1:1 as long as that needs at most 3.2x overview).

Both modes: grayscale -> auto-invert when dark (mean < 115) ->
ImageOps.autocontrast(cutoff=1) -> crop (zoom) / resize (LANCZOS) ->
gentle UnsharpMask -> 8-bit mode L output (600x660 canvas).
"""
from __future__ import annotations

import time

from PIL import Image, ImageFilter, ImageOps, ImageStat

MAIN_W, MAIN_H = 600, 660
DARK_THRESHOLD = 115

MODES = ("overview", "zoom")
DEFAULT_MODE = "overview"
ZOOM_FACTOR = 2.2            # zoom scale relative to the overview scale
ZOOM_MAX_FACTOR = 3.2        # ...but never further than this (keeps ~1:1 clarity)
DEFAULT_CX = 0.50
DEFAULT_CY = 0.55


def normalize_mode(mode: str | None) -> str:
    m = str(mode or "").strip().lower()
    if m in ("auto", ""):
        return DEFAULT_MODE
    return m if m in MODES else DEFAULT_MODE


def normalize_center(cx, cy) -> tuple[float, float]:
    def _c(v, default):
        try:
            f = float(v)
        except (TypeError, ValueError):
            return default
        if f != f:  # NaN
            return default
        return max(0.0, min(1.0, f))
    return _c(cx, DEFAULT_CX), _c(cy, DEFAULT_CY)


def _unsharp(g: Image.Image, mode: str) -> Image.Image:
    if mode == "zoom":
        # zoom sits around 1:1; keep it crisp without halos/noise
        return g.filter(ImageFilter.UnsharpMask(radius=1.0, percent=100, threshold=3))
    return g.filter(ImageFilter.UnsharpMask(radius=1.0, percent=105, threshold=2))


def eink_process(img: Image.Image, mode: str = DEFAULT_MODE, agent: str | None = None,
                 cx: float = DEFAULT_CX, cy: float = DEFAULT_CY) -> tuple[Image.Image, dict]:
    """Return (canvas L 600x660, meta dict).  `mode` is 'overview' or 'zoom'."""
    t0 = time.perf_counter()
    mode = normalize_mode(mode)
    cx, cy = normalize_center(cx, cy)
    src_w, src_h = img.size

    # ---- 1) grayscale + dark-theme auto invert + contrast --------------------
    g = img.convert("L")
    mean_before = float(ImageStat.Stat(g).mean[0])
    inverted = mean_before < DARK_THRESHOLD
    if inverted:
        g = ImageOps.invert(g)
    g = ImageOps.autocontrast(g, cutoff=1)

    w, h = g.size
    canvas = Image.new("L", (MAIN_W, MAIN_H), 255)
    base = {
        "mode": mode, "agent": agent or "", "inverted": inverted,
        "mean_before": round(mean_before, 1), "src_size": [src_w, src_h],
        "rotated": False, "out_size": [MAIN_W, MAIN_H], "out_mode": "L",
    }

    if mode == "zoom":
        # ---- 2z) zoom: crop a 600:660 region around (cx, cy), then FILL -------
        s0 = min(MAIN_W / float(w), MAIN_H / float(h))                       # overview scale
        zoom_scale = max(s0 * ZOOM_FACTOR, min(1.0, s0 * ZOOM_MAX_FACTOR))   # ~2.2x, >= ~1:1
        cw = min(w, MAIN_W / zoom_scale)
        ch = min(h, MAIN_H / zoom_scale)
        # keep the crop aspect exactly 600:660 after clamping to the source
        if cw / ch > MAIN_W / MAIN_H:
            cw = ch * MAIN_W / MAIN_H
        else:
            ch = cw * MAIN_H / MAIN_W
        cw = max(1.0, min(cw, float(w)))
        ch = max(1.0, min(ch, float(h)))
        px, py = cx * w, cy * h
        x0 = min(max(px - cw / 2.0, 0.0), w - cw)
        y0 = min(max(py - ch / 2.0, 0.0), h - ch)
        box = (int(round(x0)), int(round(y0)), int(round(x0 + cw)), int(round(y0 + ch)))
        g = g.crop(box)
        g = g.resize((MAIN_W, MAIN_H), Image.LANCZOS)
        g = _unsharp(g, "zoom")
        canvas.paste(g, (0, 0))
        eff_scale = MAIN_W / float(box[2] - box[0])
        base.update({
            "scale": round(eff_scale, 3),
            "overview_scale": round(s0, 3),
            "zoom_ratio": round(eff_scale / s0, 2),
            "zoom_box": list(box),
            "zoom_size": [box[2] - box[0], box[3] - box[1]],
            "center_requested": [round(cx, 3), round(cy, 3)],
            "center_actual": [round((box[0] + box[2]) / 2.0 / w, 3), round((box[1] + box[3]) / 2.0 / h, 3)],
            "content_rect": [0, 0, MAIN_W, MAIN_H],
            "process_ms": round((time.perf_counter() - t0) * 1000, 1),
        })
        return canvas, base

    # ---- 2o) overview: upright, CONTAIN inside 600x660, centred on white ------
    scale = min(MAIN_W / float(w), MAIN_H / float(h))
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    if (nw, nh) != (w, h):
        g = g.resize((nw, nh), Image.LANCZOS)
    g = _unsharp(g, "overview")
    ox, oy = (MAIN_W - nw) // 2, (MAIN_H - nh) // 2
    canvas.paste(g, (ox, oy))
    base.update({
        "scale": round(scale, 3),
        "content_rect": [ox, oy, nw, nh],
        "center_requested": [round(cx, 3), round(cy, 3)],
        "process_ms": round((time.perf_counter() - t0) * 1000, 1),
    })
    return canvas, base


def tap_to_normalized(overview_rect, main_x: float, main_y: float) -> tuple[float, float]:
    """Map a tap inside the 600x660 main area back to normalised source coords
    using the content_rect (ox, oy, nw, nh) of the overview image just shown.
    Taps on the white margin clamp to [0.0, 1.0]."""
    if not overview_rect:
        return DEFAULT_CX, DEFAULT_CY
    ox, oy, nw, nh = overview_rect
    if not nw or not nh:
        return DEFAULT_CX, DEFAULT_CY
    cx = (main_x - ox) / float(nw)
    cy = (main_y - oy) / float(nh)
    return max(0.0, min(1.0, cx)), max(0.0, min(1.0, cy))


if __name__ == "__main__":
    import json
    import os
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    src = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.environ.get("TEMP", "."), "cap_orca.png")
    im = Image.open(src).convert("RGB")
    for mode in MODES:
        out, meta = eink_process(im, mode, None, DEFAULT_CX, DEFAULT_CY)
        dst = os.path.splitext(src)[0] + f"_{mode}.png"
        out.save(dst)
        print(mode, json.dumps(meta, ensure_ascii=False), "->", dst)
