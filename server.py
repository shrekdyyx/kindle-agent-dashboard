# -*- coding: utf-8 -*-
"""Kindle KT2 dashboard HTTP service (Windows host, default port 8765).

Endpoints
  GET /dashboard.png[?force=1]   600x800 8-bit grayscale PNG (+ ETag / X-State-Hash)
  GET /status.json[?force=1]     structured state of Orca / DSH / Antigravity
  GET /health                    200 liveness probe
  GET /                          short usage text

Read-only towards Orca / DSH / Antigravity. Nothing is ever sent to external services.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import collectors  # noqa: E402
import render  # noqa: E402
import v2_session  # noqa: E402
import v2_windows  # noqa: E402
import v3_tracker  # noqa: E402

log = logging.getLogger("kindle-dashboard")
STARTED_EPOCH = time.time()


# ---------------------------------------------------------------------------
# snapshot / cache
# ---------------------------------------------------------------------------
class SnapshotManager:
    """Collects + renders on demand with a short TTL cache.

    * normal requests reuse a snapshot up to `ttl` seconds old
    * force=1 always triggers a fresh collect + render, but concurrent forced
      requests that arrive while a refresh is already running share its result
      instead of stacking up.
    """

    def __init__(self, ttl: float = 4.0):
        self.ttl = ttl
        self._lock = threading.Lock()
        self._snap: dict | None = None
        self.refresh_count = 0
        self.last_failure: str | None = None

    def get(self, force: bool = False) -> dict:
        now = time.time()
        snap = self._snap
        if not force and snap is not None and (now - snap["rendered_epoch"]) < self.ttl:
            return snap
        req_start = now
        with self._lock:
            now = time.time()
            snap = self._snap
            if not force and snap is not None and (now - snap["rendered_epoch"]) < self.ttl:
                return snap
            if force and snap is not None and snap["rendered_epoch"] >= req_start:
                return snap  # a refresh completed while we were waiting for the lock
            try:
                new = self._build()
            except Exception as e:  # keep serving the previous good snapshot if we have one
                self.last_failure = f"{type(e).__name__}: {e}"
                log.exception("snapshot build failed")
                if snap is not None:
                    return snap
                raise
            self._snap = new
            self.refresh_count += 1
            return new

    def _build(self) -> dict:
        t0 = time.perf_counter()
        state = collectors.collect_all()
        t1 = time.perf_counter()
        now = datetime.now().astimezone()
        png = render.render_png(state, now)
        t2 = time.perf_counter()
        collect_ms = round((t1 - t0) * 1000, 1)
        render_ms = round((t2 - t1) * 1000, 1)
        total_ms = round((t2 - t0) * 1000, 1)
        etag = hashlib.sha256(png).hexdigest()[:32]
        state["rendered_at"] = now.isoformat(timespec="seconds")
        state["timings"] = {
            "collect_ms": collect_ms,
            "render_ms": render_ms,
            "total_ms": total_ms,
            "png_bytes": len(png),
            "png_size": [render.W, render.H],
        }
        state["png_etag"] = etag
        snap = {
            "png": png,
            "state": state,
            "etag": etag,
            "state_hash": state.get("state_hash"),
            "rendered_epoch": time.time(),
            "rendered_at": now.isoformat(timespec="seconds"),
            "collect_ms": collect_ms,
            "render_ms": render_ms,
            "total_ms": total_ms,
        }
        log.info("snapshot built: hash=%s etag=%s collect=%.0fms render=%.0fms total=%.0fms png=%dB running=%s pending=%s online=%s/3",
                 snap["state_hash"], etag, collect_ms, render_ms, total_ms, len(png),
                 state.get("summary", {}).get("running_total"), state.get("summary", {}).get("pending_total"),
                 state.get("summary", {}).get("online_sources"))
        return snap

    def snap_age(self) -> float | None:
        snap = self._snap
        return None if snap is None else max(0.0, time.time() - snap["rendered_epoch"])


SNAPS: SnapshotManager = SnapshotManager(ttl=4.0)


def _ascii_header(s: str) -> str:
    """HTTP header values must stay single-line ASCII."""
    return " ".join(str(s).split()).encode("ascii", "replace").decode("ascii")


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "KindleDashboard/1.0"
    protocol_version = "HTTP/1.1"
    timeout = 20  # drop idle keep-alive connections instead of pinning a thread forever

    # -- helpers -------------------------------------------------------------
    def log_message(self, fmt, *args):  # route BaseHTTPRequestHandler noise to our logger
        log.debug("%s %s", self.address_string(), fmt % args)

    def _send(self, code: int, body: bytes, content_type: str, headers: dict | None = None, head_only: bool = False):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if not head_only and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def _json(self, code: int, obj, headers: dict | None = None, head_only: bool = False):
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8", headers, head_only)

    def _parse(self):
        u = urlsplit(self.path)
        qs = parse_qs(u.query)
        force = str((qs.get("force") or ["0"])[0]).lower() in ("1", "true", "yes", "on")
        return u.path.rstrip("/") or "/", qs, force

    def _if_none_match(self) -> str:
        return (self.headers.get("If-None-Match") or "").strip()

    # ---- v2 interactive pages (/view, /tap, /screenshot.png) ----------------
    def _send_v2(self, resp: dict, head_only: bool = False):
        headers = {
            "X-Action": resp["action"],
            "X-Page": resp.get("page") or "",
            "X-Agent": resp.get("agent") or "",
            "X-Mode": resp.get("mode") or "",
            "X-Tap": _ascii_header(resp.get("tap") or ""),
            "X-Capture": resp.get("capture") or "",
            "X-Capture-Method": _ascii_header(resp.get("capture_method") or ""),
            "X-Capture-Ms": str(resp.get("capture_ms", 0)),
            "X-Zoom-Center": _ascii_header(resp.get("zoom_center") or ""),
            "X-Zoom-Ratio": _ascii_header(resp.get("zoom_ratio_str") or ""),
            "X-Zoom-Box": _ascii_header(resp.get("zoom_box_str") or ""),
            "X-Window-Rect": _ascii_header(resp.get("window_rect_str") or ""),
            "X-Click-Mode": "1" if resp.get("click_mode") else "0",
            "X-Click-Status": _ascii_header(resp.get("click_status") or ""),
            "X-Click-Target": _ascii_header(resp.get("click_target") or ""),
            "X-Click-Reason": _ascii_header(resp.get("click_reason") or ""),
            "X-Batt": _ascii_header(resp.get("batt_str") or ""),
            "X-Chg": _ascii_header(resp.get("chg_str") or ""),
            "X-Wake": _ascii_header(resp.get("wake_action") or ""),
            "X-Total-Ms": str(resp.get("total_ms", 0)),
            "X-Rendered-At": resp.get("rendered_at") or "",
            "ETag": f'"{resp["etag"]}"',
            "X-State-Hash": resp.get("state_hash") or "",
            "Cache-Control": "no-store",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Expose-Headers": ("X-Action, X-Page, X-Agent, X-Mode, X-Tap, X-Capture, "
                                              "X-Capture-Method, X-Capture-Ms, X-Zoom-Center, X-Zoom-Ratio, "
                                              "X-Zoom-Box, X-Window-Rect, X-Click-Mode, X-Click-Status, "
                                              "X-Click-Target, X-Click-Reason, X-Batt, X-Chg, X-Wake, "
                                              "X-Total-Ms, X-Rendered-At, ETag, X-State-Hash"),
        }
        self._note = (f"action={resp['action']} page={resp.get('page') or '-'} agent={resp.get('agent') or '-'} "
                      f"mode={resp.get('mode') or '-'} zoom_center={resp.get('zoom_center') or '-'} "
                      f"zoom_ratio={resp.get('zoom_ratio_str') or '-'} "
                      f"click_mode={1 if resp.get('click_mode') else 0} "
                      f"click_status={resp.get('click_status') or '-'} target={resp.get('click_target') or '-'} "
                      f"click_reason={resp.get('click_reason') or '-'} "
                      f"batt={resp.get('batt_str') or '-'} chg={resp.get('chg_str') or '-'} "
                      f"wake={resp.get('wake_action') or '-'} "
                      f"capture={resp.get('capture') or '-'} "
                      f"method={resp.get('capture_method') or '-'} capture_ms={resp.get('capture_ms', 0)} "
                      f"total_ms={resp.get('total_ms', 0)}")
        self._send(200, resp["png"], "image/png", headers, head_only)

    def _int_qs(self, qs, name, default=-1):
        try:
            return int(str((qs.get(name) or [default])[0]).strip())
        except Exception:
            return default

    def _battery_qs(self, qs):
        """Optional Kindle battery query params: batt=0..100, chg=0|1 (blank -> None)."""
        batt = (qs.get("batt") or [None])[0]
        chg = (qs.get("chg") or [None])[0]
        if batt is not None:
            batt = str(batt).strip()
            if batt == "":
                batt = None
        if chg is not None:
            chg = str(chg).strip()
        return batt, chg

    # -- routing -------------------------------------------------------------
    def do_GET(self):
        self._dispatch(head_only=False)

    def do_HEAD(self):
        self._dispatch(head_only=True)

    def _dispatch(self, head_only: bool):
        t0 = time.perf_counter()
        path, qs, force = self._parse()
        code = 200
        self._note = ""
        try:
            if path == "/view":
                batt_q, chg_q = self._battery_qs(qs)
                self._send_v2(v2_session.SESSION.view(batt=batt_q, chg=chg_q), head_only)
                return

            if path == "/tap":
                x = self._int_qs(qs, "x", -1)
                y = self._int_qs(qs, "y", -1)
                dry = str((qs.get("dry_run") or ["0"])[0]).strip().lower() in ("1", "true", "yes", "on")
                batt_q, chg_q = self._battery_qs(qs)
                resp = v2_session.SESSION.tap(x, y, dry_run=dry, batt=batt_q, chg=chg_q)
                if resp.get("click_status") == "executed" and resp.get("click_target"):
                    self._note_extra = f" (clicked at {resp['click_target']} on window)"
                self._send_v2(resp, head_only)
                return

            if path == "/screenshot.png":
                agent = str((qs.get("agent") or [""])[0]).strip().lower()
                if agent not in v2_session.AGENT_ORDER:
                    code = 400
                    self._json(400, {"ok": False, "error": "agent must be one of orca|dsh|antigravity"},
                               {"Cache-Control": "no-store"}, head_only)
                    return
                mode = str((qs.get("mode") or ["auto"])[0]).strip().lower()
                cx = (qs.get("cx") or [None])[0]
                cy = (qs.get("cy") or [None])[0]
                wake = str((qs.get("wake") or ["1"])[0]).strip().lower() not in ("0", "false", "no", "off")
                batt_q, chg_q = self._battery_qs(qs)
                self._send_v2(v2_session.SESSION.preview_screenshot(agent, mode, cx, cy, wake=wake,
                                                                    batt=batt_q, chg=chg_q), head_only)
                return
            if path == "/health":
                age = SNAPS.snap_age()
                payload = {
                    "ok": True,
                    "service": "kindle-dashboard",
                    "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "uptime_s": round(time.time() - STARTED_EPOCH, 1),
                    "ttl_s": SNAPS.ttl,
                    "snapshot_age_s": None if age is None else round(age, 1),
                    "refreshes": SNAPS.refresh_count,
                    "last_failure": SNAPS.last_failure,
                }
                self._json(200, payload, {"Cache-Control": "no-store"}, head_only)
                return

            if path == "/dashboard.png":
                try:
                    snap = SNAPS.get(force=force)
                except Exception as e:
                    code = 503
                    self._send(503, f"dashboard temporarily unavailable: {type(e).__name__}".encode("utf-8"),
                               "text/plain; charset=utf-8", {"Retry-After": "2", "Cache-Control": "no-store"}, head_only)
                    return
                etag_hdr = f'"{snap["etag"]}"'
                headers = {
                    "ETag": etag_hdr,
                    "X-State-Hash": snap["state_hash"],
                    "X-Rendered-At": snap["rendered_at"],
                    "X-Collect-Ms": str(snap["collect_ms"]),
                    "X-Render-Ms": str(snap["render_ms"]),
                    "X-Total-Ms": str(snap["total_ms"]),
                    "Cache-Control": "no-store" if force else f"public, max-age={max(0, int(SNAPS.ttl) - 1)}",
                    "Access-Control-Allow-Origin": "*",
                }
                if not force and self._if_none_match() in (etag_hdr, f"W/{etag_hdr}"):
                    code = 304
                    self.send_response(304)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._send(200, snap["png"], "image/png", headers, head_only)
                return

            if path == "/status.json":
                try:
                    snap = SNAPS.get(force=force)
                except Exception as e:
                    code = 503
                    self._json(503, {"ok": False, "error": f"temporarily unavailable: {type(e).__name__}"},
                               {"Retry-After": "2", "Cache-Control": "no-store"}, head_only)
                    return
                st = snap["state"]
                # v3: expose recently-completed transitions + tracker status (do not mutate the cached snapshot)
                try:
                    st = dict(st)
                    st["recently_completed"] = v3_tracker.TRACKER.recently_completed()
                    st["tracker"] = v3_tracker.TRACKER.info()
                except Exception as e:
                    st = dict(st)
                    st["recently_completed"] = {}
                    st["tracker"] = {"error": str(e)[:120]}
                etag_hdr = f'"{snap["etag"]}"'
                headers = {
                    "ETag": etag_hdr,
                    "X-State-Hash": snap["state_hash"],
                    "Cache-Control": "no-store" if force else "no-cache",
                    "Access-Control-Allow-Origin": "*",
                }
                if not force and self._if_none_match() in (etag_hdr, f"W/{etag_hdr}"):
                    code = 304
                    self.send_response(304)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._json(200, st, headers, head_only)
                return

            if path == "/":
                body = (
                    "Kindle Dashboard v2\n"
                    "  GET /view                     reset to home page, 600x800 gray PNG (X-Action: render)\n"
                    "  GET /tap?x=X&y=Y              interactive tap -> PNG + X-Action: render|exit\n"
                    "  GET /screenshot.png?agent=orca|dsh|antigravity&mode=auto|fit|rotate[&wake=0]   preview (wakes window by default)\n"
                    "  GET /dashboard.png[?force=1]  legacy v1 overview PNG\n"
                    "  GET /status.json[?force=1]    structured state JSON\n"
                    "  GET /health                   liveness\n"
                ).encode("utf-8")
                self._send(200, body, "text/plain; charset=utf-8", {"Cache-Control": "no-store"}, head_only)
                return

            code = 404
            self._json(404, {"ok": False, "error": "not found", "paths": ["/dashboard.png", "/status.json", "/health"]},
                       {"Cache-Control": "no-store"}, head_only)
        except Exception:
            log.exception("unhandled error handling %s", self.path)
            code = 500
            try:
                self._send(500, b"internal error", "text/plain; charset=utf-8", {"Connection": "close"}, head_only)
            except Exception:
                pass
        finally:
            note = (" | " + self._note) if getattr(self, "_note", "") else ""
            log.info("%s %s -> %s %.0fms%s", "HEAD" if head_only else "GET", self.path, code,
                     (time.perf_counter() - t0) * 1000, note)


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            return
        log.exception("connection error from %s", client_address)


# ---------------------------------------------------------------------------
# logging / entrypoint
# ---------------------------------------------------------------------------
def setup_logging(log_file: str | None, verbose: bool = False):
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    if log_file:
        os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
        fh = RotatingFileHandler(log_file, maxBytes=1_500_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)
    if sys.stdout is not None:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        log.addHandler(sh)
    log.propagate = False


def write_pid(path: str):
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="ascii") as f:
            f.write(str(os.getpid()))
    except Exception:
        log.exception("could not write pid file %s", path)


def run_once(out_png: str, out_json: str | None = None) -> int:
    t0 = time.perf_counter()
    state = collectors.collect_all()
    t1 = time.perf_counter()
    png = render.render_png(state)
    t2 = time.perf_counter()
    state["rendered_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    state["timings"] = {
        "collect_ms": round((t1 - t0) * 1000, 1),
        "render_ms": round((t2 - t1) * 1000, 1),
        "total_ms": round((t2 - t0) * 1000, 1),
        "png_bytes": len(png),
        "png_size": [render.W, render.H],
    }
    with open(out_png, "wb") as f:
        f.write(png)
    if out_json:
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    if sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        print(json.dumps({"png": out_png, "state_hash": state.get("state_hash"), "summary": state.get("summary"),
                          "timings": state["timings"]}, ensure_ascii=False))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Kindle KT2 dashboard service")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--ttl", type=float, default=4.0, help="snapshot cache TTL in seconds (default 4)")
    ap.add_argument("--log-file", default=os.path.join(BASE_DIR, "logs", "server.log"))
    ap.add_argument("--pid-file", default=os.path.join(BASE_DIR, "logs", "server.pid"))
    ap.add_argument("--once", action="store_true", help="collect + render once, write PNG, exit")
    ap.add_argument("--out", default=os.path.join(BASE_DIR, "preview.png"))
    ap.add_argument("--out-json", default=None)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--tracker-interval", type=float,
                    default=float(os.environ.get("KINDLE_TRACKER_INTERVAL", "8")),
                    help="v3 completion tracker poll interval in seconds (5..10, default 8)")
    ap.add_argument("--tracker-ttl", type=float, default=float(os.environ.get("KINDLE_TRACKER_TTL", "7200")),
                    help="seconds an unseen '刚完成' entry stays visible (default 7200 = 2h)")
    args = ap.parse_args(argv)

    if args.once:
        return run_once(args.out, args.out_json)

    setup_logging(args.log_file, args.verbose)
    SNAPS.ttl = args.ttl

    server = DashboardServer((args.host, args.port), Handler)
    write_pid(args.pid_file)
    log.info("listening on http://%s:%d (ttl=%.1fs pid=%d)", args.host, args.port, args.ttl, os.getpid())
    try:
        log.info("v3 dpi awareness: %s", json.dumps(v2_windows.dpi_awareness_info(), ensure_ascii=False))
    except Exception:
        log.exception("dpi info failed")

    # v3: background completion tracker (running -> completed), serialised with /view via COLLECT_LOCK
    interval = max(5.0, min(10.0, float(args.tracker_interval)))
    if abs(interval - args.tracker_interval) > 1e-6:
        log.info("tracker interval %.1fs clamped to %.1fs (allowed 5..10)", args.tracker_interval, interval)
    v3_tracker.TRACKER.interval_s = interval
    v3_tracker.TRACKER.ttl_s = max(60.0, float(args.tracker_ttl))
    v3_tracker.TRACKER.start(collectors.collect_all)
    log.info("v3 completion tracker started (interval=%.1fs ttl=%.0fs)", interval, v3_tracker.TRACKER.ttl_s)

    # warm the first snapshot in the background so /health answers immediately
    def _warm():
        try:
            SNAPS.get(force=True)
        except Exception:
            log.exception("initial snapshot failed (will retry on request)")

    threading.Thread(target=_warm, name="warmup", daemon=True).start()

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            v3_tracker.TRACKER.stop()
        except Exception:
            pass
        server.server_close()
        try:
            if os.path.isfile(args.pid_file) and open(args.pid_file).read().strip() == str(os.getpid()):
                os.remove(args.pid_file)
        except Exception:
            pass
        log.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
