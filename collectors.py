# -*- coding: utf-8 -*-
"""Read-only collectors for the Kindle dashboard.

Three sources, each isolated so that one failing / offline source never breaks
the others:
  * Orca        - via the orca CLI (JSON output), read-only
  * DSH         - ~/.dsh/sessions/*/*/session.v4.jsonl.zstd (read-only) + process check
  * Antigravity - ~/.gemini/antigravity state (read-only) + process / hub check

Nothing in here writes to any of the source applications or their data.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import psutil

try:
    import zstandard as zstd
except Exception:  # pragma: no cover - optional at import time
    zstd = None

HOME = os.path.expanduser("~")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# ---------------------------------------------------------------------------
# tunables
# ---------------------------------------------------------------------------
ORCA_CMD_TIMEOUT = 6.0          # seconds per orca CLI call
DSH_MAX_SESSIONS = 8            # sessions parsed per refresh (newest first)
DSH_RUNNING_GRACE = 10 * 60     # non-terminal session with output this recent => running
DSH_QUIET_GRACE = 6 * 3600      # non-terminal session quiet up to 6h => still running (slow)
ORCA_EXE_CANDIDATES = [
    os.path.join(HOME, "AppData", "Local", "Programs", "orca", "resources", "bin", "orca.exe"),
    os.environ.get("ORCA_EXE", ""),
]


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def now_iso(ts: float | None = None) -> str:
    if ts is None:
        ts = time.time()
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _iso_or_none(ts: float | None) -> str | None:
    if not ts:
        return None
    try:
        return now_iso(ts)
    except Exception:
        return None


def _find_orca_exe() -> str:
    for c in ORCA_EXE_CANDIDATES:
        if c and os.path.isfile(c):
            return c
    w = shutil.which("orca")
    if w:
        return w
    raise FileNotFoundError("orca CLI not found")


def run_orca(args: list[str], timeout: float = ORCA_CMD_TIMEOUT) -> dict:
    """Run an orca CLI subcommand and return its JSON `result` object."""
    exe = _find_orca_exe()
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    p = subprocess.run(
        [exe, *args],
        cwd=HOME,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )
    out = p.stdout.decode("utf-8-sig", "replace").strip()
    err = p.stderr.decode("utf-8-sig", "replace").strip()
    if p.returncode != 0:
        raise RuntimeError(f"exit {p.returncode}: {(err or out)[:160]}")
    try:
        data = json.loads(out)
    except Exception as e:
        raise RuntimeError(f"invalid JSON: {e}: {out[:120]}")
    if isinstance(data, dict) and data.get("ok") is False:
        e = data.get("error") or {}
        raise RuntimeError(e.get("message") or str(e)[:160])
    return data.get("result", data) if isinstance(data, dict) else data


def clean_snippet(text, max_len: int = 88) -> str:
    """Turn an agent prompt / message into one compact readable line."""
    if not text:
        return ""
    s = str(text).replace("\r", "\n")
    # A handoff / group prompt is often one long single line:
    #   "──── From: ... (handoff) ──── Subject: <subject>"
    if "Subject:" in s:
        s = s.split("Subject:", 1)[1].split("\n", 1)[0].strip()
    else:
        lines = [ln.strip() for ln in s.split("\n") if ln.strip()]
        keep = []
        for ln in lines:
            if set(ln) <= set("─-—=~_ "):
                continue
            if ln.startswith(("From:", "To:", "Cc:", "────", "====", "```")):
                continue
            keep.append(ln)
        s = " ".join(keep)
    s = re.sub(r"[#*`>_~|]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return ""
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


# ---------------------------------------------------------------------------
# Orca
# ---------------------------------------------------------------------------
def _clean_question(q) -> str:
    """Orca items store the ask as a small event dump string; pull out the text."""
    s = str(q or "")
    m = re.search(r"['\"]text['\"]\s*:\s*['\"](.+?)['\"]\s*[,}]", s)
    if m:
        s = m.group(1)
    s = s.strip().strip("{}'\" ")
    return clean_snippet(s, 90)


def _orca_items_for_bot(bot_name: str):
    res = run_orca(["bot", "item", "list", "--bot", bot_name, "--json"], timeout=ORCA_CMD_TIMEOUT)
    return res


def collect_orca() -> dict:
    t0 = time.perf_counter()
    out = {
        "name": "orca",
        "status": "online",
        "error": None,
        "bots": [],
        "running": [],
        "blocked": [],
        "needs_you": [],
        "items_counts": {},
        "items_open_total": 0,
        "worktrees_active": 0,
        "worktrees_total": 0,
    }
    errors: list[str] = []

    # --- bots (also tells us which bots to ask for items) --------------------
    bots: list[dict] = []
    try:
        res = run_orca(["bot", "list", "--json"])
        for b in res.get("bots", []) or []:
            bots.append({
                "name": b.get("name"),
                "agent": b.get("agent"),
                "paused": bool(b.get("paused")),
                "chats": (b.get("chats") or {}).get("count"),
                "specialty": clean_snippet(b.get("specialty") or "", 40),
            })
    except Exception as e:
        errors.append(f"bot list: {e}")

    # --- items per bot (parallel, each call independent) --------------------
    if bots:
        names = [b["name"] for b in bots if b.get("name")]
        with ThreadPoolExecutor(max_workers=min(6, len(names) or 1)) as ex:
            futures = [(n, ex.submit(_orca_items_for_bot, n)) for n in names]
            for name, fut in futures:
                try:
                    res = fut.result(timeout=ORCA_CMD_TIMEOUT + 3)
                except Exception as e:
                    errors.append(f"items[{name}]: {e}")
                    continue
                for it in res.get("items", []) or []:
                    st = str(it.get("status") or "").lower()
                    out["items_counts"][st] = out["items_counts"].get(st, 0) + 1
                    if st != "closed":
                        out["items_open_total"] += 1
                    if st == "needs_you":
                        out["needs_you"].append({
                            "bot": name,
                            "number": it.get("number"),
                            "title": clean_snippet(it.get("title") or "", 90),
                            "question": _clean_question(it.get("question")),
                            "updated_at": _iso_or_none((it.get("updatedAt") or 0) / 1000.0),
                        })
    out["bots"] = bots

    # --- worktrees + agents (running / blocked) ------------------------------
    try:
        res = run_orca(["worktree", "ps", "--json"], timeout=ORCA_CMD_TIMEOUT + 2)
        wts = res.get("worktrees", []) or []
        out["worktrees_total"] = len(wts)
        out["worktrees_active"] = sum(1 for w in wts if w.get("isActive"))
        for wt in wts:
            for a in wt.get("agents", []) or []:
                st = str(a.get("state") or "").lower()
                if st not in ("working", "blocked", "waiting"):
                    continue
                info = {
                    "workspace": wt.get("displayName") or wt.get("repo") or "",
                    "bot": wt.get("bot"),
                    "agent": a.get("agentType") or "",
                    "conversation": a.get("conversationName") or a.get("displayName") or "",
                    "state": st,
                    "task_title": clean_snippet(a.get("taskTitle") or "", 80),
                    "prompt": clean_snippet(a.get("prompt") or "", 90),
                    "last_message": clean_snippet(a.get("lastAssistantMessage") or "", 90),
                    "updated_at": _iso_or_none((a.get("updatedAt") or 0) / 1000.0),
                    "since": _iso_or_none((a.get("stateStartedAt") or 0) / 1000.0),
                    "session": a.get("orcaSessionId"),
                }
                if st == "working":
                    out["running"].append(info)
                else:
                    out["blocked"].append(info)
    except Exception as e:
        errors.append(f"worktree ps: {e}")

    # deterministic ordering: most recently updated first
    out["running"].sort(key=lambda x: x.get("updated_at") or "", reverse=True)
    out["needs_you"].sort(key=lambda x: x.get("updated_at") or "", reverse=True)

    if errors:
        out["error"] = "；".join(errors)[:300]
        out["status"] = "degraded" if (bots or out["running"] or out["needs_you"] or out["worktrees_total"]) else "error"
    out["collect_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


# ---------------------------------------------------------------------------
# DSH (DeepSeek Harness)
# ---------------------------------------------------------------------------
_DSH_CACHE: dict[str, tuple[int, int, dict]] = {}
_DSH_LOCK = threading.RLock()


def _extract_text_from_content(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, dict) and c.get("type") in ("text", "input_text") and isinstance(c.get("text"), str):
                parts.append(c["text"])
        return "\n".join(parts)
    return ""


def _dsh_parse_stream(stream) -> dict:
    meta = None
    title = ""
    last_user = ""
    turns = 0
    model = ""
    last_raw = None
    last_ts_seen = None
    buf = b""
    while True:
        chunk = stream.read(1 << 20)
        if not chunk:
            break
        buf += chunk
        while True:
            i = buf.find(b"\n")
            if i < 0:
                break
            line, buf = buf[:i], buf[i + 1:]
            if not line.strip():
                continue
            last_raw = line
            if b'"type":"' not in line:
                continue
            if meta is None and b'"type":"session"' in line:
                try:
                    meta = json.loads(line)
                except Exception:
                    pass
                continue
            interesting = (
                b'"type":"session/title",' in line
                or b'"type":"user/message",' in line
                or b'"type":"turn/start",' in line
                or b'"type":"request/context",' in line
            )
            if not interesting:
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            t = ev.get("type")
            d = ev.get("data") or {}
            if t == "session/title":
                if d.get("title"):
                    title = str(d.get("title"))
            elif t == "user/message":
                txt = _extract_text_from_content(d.get("content"))
                if txt.strip():
                    last_user = txt.strip()
            elif t == "turn/start":
                turns += 1
            elif t == "request/context":
                model = f"{d.get('provider', '')}/{d.get('model', '')}".strip("/")
    if buf.strip():
        last_raw = buf
        try:
            ev = json.loads(buf)
            if ev.get("type") == "session" and meta is None:
                meta = ev
        except Exception:
            pass

    last_event = {}
    if last_raw:
        try:
            last_event = json.loads(last_raw)
        except Exception:
            last_event = {}
    lt = last_event.get("type") or ""
    ts = last_event.get("time") or last_ts_seen or (meta or {}).get("createdAt")
    return {
        "session_id": (meta or {}).get("id") or "",
        "cwd": (meta or {}).get("cwd") or "",
        "created_at": ((meta or {}).get("createdAt") or 0) / 1000.0 or None,
        "title": title.strip(),
        "last_user": last_user,
        "turns": turns,
        "model": model,
        "last_type": lt,
        "last_reason": ((last_event.get("data") or {}).get("reason") or {}).get("kind") if isinstance(last_event.get("data"), dict) else None,
        "last_ts": (ts / 1000.0) if ts else None,
    }


def _dsh_parse_file(path: str) -> dict:
    if path.endswith(".zstd"):
        if zstd is None:
            raise RuntimeError("python zstandard module is not available")
        with open(path, "rb") as f:
            with zstd.ZstdDecompressor().stream_reader(f) as r:
                return _dsh_parse_stream(r)
    with open(path, "rb") as f:
        return _dsh_parse_stream(f)


def _dsh_session_files() -> list[dict]:
    root = os.path.join(HOME, ".dsh", "sessions")
    out: list[dict] = []
    if not os.path.isdir(root):
        return out
    try:
        for proj in os.scandir(root):
            if not proj.is_dir():
                continue
            try:
                for sess in os.scandir(proj.path):
                    if not sess.is_dir():
                        continue
                    for fn in ("session.v4.jsonl.zstd", "session.v4.jsonl"):
                        p = os.path.join(sess.path, fn)
                        try:
                            st = os.stat(p)
                        except OSError:
                            continue
                        out.append({"path": p, "mtime_ns": st.st_mtime_ns, "size": st.st_size,
                                    "project": proj.name, "session_dir": sess.name})
                        break
            except OSError:
                continue
    except OSError:
        return out
    return out


def _dsh_process_running() -> bool:
    try:
        for p in psutil.process_iter(["name"]):
            n = (p.info.get("name") or "").lower()
            if n in ("deepseek harness.exe", "deepseek harness"):
                return True
    except Exception:
        pass
    return False


def collect_dsh() -> dict:
    t0 = time.perf_counter()
    out = {
        "name": "dsh",
        "status": "offline",
        "error": None,
        "app_running": False,
        "session_total": 0,
        "running_count": 0,
        "sessions": [],
    }
    errors: list[str] = []
    try:
        out["app_running"] = _dsh_process_running()
    except Exception as e:
        errors.append(f"process: {e}")

    try:
        files = _dsh_session_files()
        out["session_total"] = len(files)
        files.sort(key=lambda f: f["mtime_ns"], reverse=True)
        picked = files[:DSH_MAX_SESSIONS]
        now = time.time()

        with _DSH_LOCK:
            live_paths = {f["path"] for f in files}
            for stale in [k for k in _DSH_CACHE if k not in live_paths]:
                _DSH_CACHE.pop(stale, None)

            raw_sessions = []
            for f in picked:
                path = f["path"]
                with _DSH_LOCK:
                    cached = _DSH_CACHE.get(path)
                parsed = None
                if cached and cached[0] == f["mtime_ns"] and cached[1] == f["size"]:
                    parsed = cached[2]
                else:
                    for attempt in range(2):
                        try:
                            parsed = _dsh_parse_file(path)
                            break
                        except Exception as e:
                            parsed = None
                            err = e
                            time.sleep(0.15)
                    if parsed is not None:
                        with _DSH_LOCK:
                            _DSH_CACHE[path] = (f["mtime_ns"], f["size"], parsed)
                    elif cached is not None:
                        parsed = cached[2]  # keep last good parse while file is mid-write
                    else:
                        parsed = {"session_id": f["session_dir"], "cwd": "", "title": "", "last_user": "",
                                  "turns": 0, "model": "", "last_type": "", "last_reason": None,
                                  "last_ts": None, "created_at": None, "parse_error": str(err)[:80]}
                if parsed is None:
                    continue

                mtime = f["mtime_ns"] / 1e9
                last_ts = parsed.get("last_ts") or mtime
                lt = parsed.get("last_type") or ""
                reason = parsed.get("last_reason")
                age = max(0.0, now - last_ts)
                if parsed.get("parse_error"):
                    state, running = "unknown", False
                elif lt in ("turn/end", "session/end-seed"):
                    state, running = "idle", False
                elif not lt:
                    state, running = "idle", False
                elif age <= DSH_RUNNING_GRACE and out["app_running"]:
                    state, running = "running", True
                elif age <= DSH_QUIET_GRACE and out["app_running"]:
                    state, running = "running_quiet", True
                elif not out["app_running"]:
                    state, running = "stalled", False
                else:
                    state, running = "stalled", False

                title = parsed.get("title") or ""
                if not title:
                    title = clean_snippet(parsed.get("last_user") or "", 30) or "(无标题会话)"
                raw_sessions.append({
                    "id": parsed.get("session_id") or f["session_dir"],
                    "title": title[:120],
                    "state": state,
                    "running": running,
                    "turns": parsed.get("turns") or 0,
                    "last_event": lt or "unknown",
                    "last_reason": reason,
                    "last_active": _iso_or_none(last_ts),
                    "last_active_epoch": last_ts,
                    "preview": clean_snippet(parsed.get("last_user") or "", 90),
                    "model": parsed.get("model") or "",
                    "workspace": os.path.basename((parsed.get("cwd") or "").rstrip("\\/")) or "",
                    "file": os.path.basename(f["path"]),
                })

        raw_sessions.sort(key=lambda s: (0 if s["running"] else 1, -(s["last_active_epoch"] or 0)))
        out["running_count"] = sum(1 for s in raw_sessions if s["running"])
        for s in raw_sessions:
            s.pop("last_active_epoch", None)
        out["sessions"] = raw_sessions

        if out["app_running"]:
            out["status"] = "online"
        elif files:
            out["status"] = "offline" if out["session_total"] else "offline"
        else:
            out["status"] = "offline"
        if errors:
            out["error"] = "；".join(errors)[:300]
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"[:300]
        out["status"] = "error"
    if errors and out["error"] is None:
        out["error"] = "；".join(errors)[:300]
        if out["status"] == "online":
            out["status"] = "degraded"
    out["collect_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


# ---------------------------------------------------------------------------
# Antigravity (anti)
# ---------------------------------------------------------------------------
_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\.(\d+))?([+-]\d{2}:?\d{2}|Z)?$")


def _parse_db_ts(s) -> float | None:
    if not s:
        return None
    m = _TS_RE.match(str(s).strip())
    if not m:
        return None
    frac = (m.group(3) or "")[:6].ljust(6, "0")
    tz = m.group(4) or "+00:00"
    if tz == "Z":
        tz = "+00:00"
    elif len(tz) == 5 and tz[0] in "+-":
        tz = tz[:3] + ":" + tz[3:]
    try:
        ts = datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}.{frac}{tz}").timestamp()
    except Exception:
        return None
    if ts < 946684800:  # before 2000 => zero / unset timestamp
        return None
    return ts


def _anti_state(status: str | None) -> str:
    s = (status or "").upper()
    if "RUNNING" in s:
        return "running"
    if "IDLE" in s:
        return "idle"
    if "WAIT" in s:
        return "waiting"
    if "ERROR" in s or "FAIL" in s:
        return "error"
    return "unknown"


def _anti_read_db(db_path: str, source: str) -> list[dict]:
    if not os.path.isfile(db_path):
        return []
    tmp = tempfile.mkdtemp(prefix="kindle-anti-")
    try:
        dst = os.path.join(tmp, "db")
        shutil.copy2(db_path, dst)
        for suf in ("-wal", "-shm"):
            if os.path.exists(db_path + suf):
                try:
                    shutil.copy2(db_path + suf, dst + suf)
                except OSError:
                    pass
        con = sqlite3.connect(dst)
        try:
            cols = {r[1] for r in con.execute("PRAGMA table_info(conversation_summaries)")}
            if not cols:
                return []
            sel = ["conversation_id", "title", "step_count", "last_modified_time", "status"]
            sel = [c for c in sel if c in cols]
            rows = con.execute(f"SELECT {', '.join(sel)} FROM conversation_summaries").fetchall()
        finally:
            con.close()
        out = []
        for r in rows:
            d = dict(zip(sel, r))
            ts = _parse_db_ts(d.get("last_modified_time"))
            if ts is None:
                continue
            out.append({
                "id": d.get("conversation_id") or "",
                "title": clean_snippet(d.get("title") or "", 80) or "(无标题会话)",
                "steps": d.get("step_count") or 0,
                "state": _anti_state(d.get("status")),
                "raw_status": d.get("status") or "",
                "last_active": now_iso(ts),
                "last_active_epoch": ts,
                "source": source,
            })
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _anti_hubs() -> list[dict]:
    d = os.path.join(HOME, ".gemini", "antigravity", "daemon")
    hubs: list[dict] = []
    if not os.path.isdir(d):
        return hubs
    for fn in sorted(glob.glob(os.path.join(d, "hub_*.json"))):
        try:
            with open(fn, "r", encoding="utf-8") as f:
                j = json.load(f)
        except Exception:
            continue
        pid = j.get("pid")
        port = j.get("httpPort")
        alive = False
        try:
            if pid and psutil.pid_exists(int(pid)):
                nm = (psutil.Process(int(pid)).name() or "").lower()
                alive = ("language" in nm) or ("antigravity" in nm) or ("hub" in nm)
        except Exception:
            alive = False
        if not alive:
            continue
        port_open = False
        try:
            if port:
                with socket.create_connection(("127.0.0.1", int(port)), timeout=0.4):
                    port_open = True
        except Exception:
            port_open = False
        hubs.append({"pid": pid, "port": port, "version": j.get("lsVersion"),
                     "port_open": port_open, "file": os.path.basename(fn)})
    return hubs


def collect_antigravity() -> dict:
    t0 = time.perf_counter()
    out = {
        "name": "antigravity",
        "status": "offline",
        "mode": "none",
        "error": None,
        "desktop_running": False,
        "language_server_running": False,
        "cli_processes": 0,
        "cli_pids": [],
        "hubs": [],
        "conversations": [],
        "running_count": 0,
        "last_active": None,
    }
    errors: list[str] = []

    # --- processes -----------------------------------------------------------
    try:
        for p in psutil.process_iter(["pid", "name"]):
            try:
                nm = (p.info.get("name") or "").lower()
                pid = p.info.get("pid")
            except Exception:
                continue
            if nm == "antigravity.exe" or nm == "antigravity":
                out["desktop_running"] = True
            elif nm == "agy.exe" or nm == "agy":
                out["cli_processes"] += 1
                if len(out["cli_pids"]) < 12:
                    out["cli_pids"].append(pid)
    except Exception as e:
        errors.append(f"process: {e}")

    try:
        hubs = _anti_hubs()
        out["hubs"] = hubs
        out["language_server_running"] = any(h.get("port_open") for h in hubs)
    except Exception as e:
        errors.append(f"hub: {e}")

    desktop_online = out["desktop_running"] or out["language_server_running"]

    # --- conversations from local state DBs (read-only copies) ---------------
    convs: list[dict] = []
    try:
        ide = _anti_read_db(os.path.join(HOME, ".gemini", "antigravity", "conversation_summaries.db"), "IDE")
        cli = _anti_read_db(os.path.join(HOME, ".gemini", "antigravity-cli", "conversation_summaries.db"), "CLI")
        by_id: dict[str, dict] = {}
        for c in ide + cli:
            key = c["id"] or c["title"]
            old = by_id.get(key)
            if old is None or (c["last_active_epoch"] or 0) > (old["last_active_epoch"] or 0):
                by_id[key] = c
        convs = sorted(by_id.values(), key=lambda c: c["last_active_epoch"] or 0, reverse=True)
    except Exception as e:
        errors.append(f"state db: {e}")

    now = time.time()
    if desktop_online:
        for c in convs:
            # trust RUNNING only when the desktop / language server is alive
            if c["state"] == "running" and (now - (c["last_active_epoch"] or 0)) > 2 * 3600:
                c["state"] = "stale_running"
    else:
        for c in convs:
            if c["state"] == "running":
                c["state"] = "idle"   # no live instance => historical status

    out["running_count"] = sum(1 for c in convs if c["state"] == "running")
    convs = convs[:6]
    for c in convs:
        c.pop("last_active_epoch", None)
        c.pop("raw_status", None)
    out["conversations"] = convs
    out["last_active"] = convs[0]["last_active"] if convs else None

    if desktop_online:
        out["status"] = "degraded" if errors else "online"
        out["mode"] = "desktop"
    elif out["cli_processes"] > 0:
        out["status"] = "degraded" if errors else "online"
        out["mode"] = "cli"
    else:
        out["status"] = "error" if errors else "offline"
        out["mode"] = "none"
    if errors:
        out["error"] = "；".join(errors)[:300]
    out["collect_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


# ---------------------------------------------------------------------------
# aggregation
# ---------------------------------------------------------------------------
def _run_isolated(fn, name: str) -> dict:
    try:
        return fn()
    except Exception as e:  # last-resort safety net; collectors already guard internally
        return {"name": name, "status": "error", "error": f"{type(e).__name__}: {e}"[:300]}


def _strip_timings(obj):
    """Remove run-specific timing fields before hashing / comparing states."""
    if isinstance(obj, dict):
        return {k: _strip_timings(v) for k, v in obj.items() if k != "collect_ms" and not k.endswith("_epoch")}
    if isinstance(obj, list):
        return [_strip_timings(v) for v in obj]
    return obj


def compute_state_hash(summary: dict, sources: dict) -> str:
    payload = json.dumps({"summary": summary, "sources": _strip_timings(sources)},
                         sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


# Global collection lock: the v3 background tracker and /view (home page) must never
# run collect_all() at the same time (Orca CLI bursts, DSH file reads, tracker order).
COLLECT_LOCK = threading.RLock()


def collect_all() -> dict:
    """Collect all three sources in parallel. Never raises for source problems.
    Serialised across callers with COLLECT_LOCK (re-entrant)."""
    with COLLECT_LOCK:
        return _collect_all_locked()


def _collect_all_locked() -> dict:
    """Implementation of collect_all(); call with COLLECT_LOCK held."""
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=3) as ex:
        f_orca = ex.submit(_run_isolated, collect_orca, "orca")
        f_dsh = ex.submit(_run_isolated, collect_dsh, "dsh")
        f_anti = ex.submit(_run_isolated, collect_antigravity, "antigravity")
        orca, dsh, anti = f_orca.result(), f_dsh.result(), f_anti.result()

    sources = {"orca": orca, "dsh": dsh, "antigravity": anti}
    running_total = len(orca.get("running") or []) + int(dsh.get("running_count") or 0) + int(anti.get("running_count") or 0)
    needs_you = orca.get("needs_you") or []
    blocked = orca.get("blocked") or []
    pending_total = len(needs_you) + len(blocked)
    errors = []
    for key, label in (("orca", "Orca"), ("dsh", "DSH"), ("antigravity", "Antigravity")):
        err = sources[key].get("error")
        if err:
            errors.append(f"{label} {err}")
    online_sources = sum(1 for s in sources.values() if s.get("status") in ("online", "degraded"))
    summary = {
        "running_total": running_total,
        "needs_you_total": len(needs_you),
        "blocked_total": len(blocked),
        "pending_total": pending_total,
        "online_sources": online_sources,
        "sources_total": 3,
        "error_count": len(errors),
    }
    state = {
        "service": "kindle-dashboard",
        "host": os.environ.get("DASHBOARD_HOST_LABEL", "local"),
        "updated_at": now_iso(),
        "state_hash": compute_state_hash(summary, sources),
        "summary": summary,
        "alerts": {
            "needs_you": needs_you,
            "blocked_agents": [
                {"bot": b.get("bot") or b.get("workspace") or "", "state": b.get("state"),
                 "label": b.get("prompt") or b.get("last_message") or b.get("task_title") or "等待确认"}
                for b in blocked
            ],
            "errors": errors,
        },
        "sources": sources,
        "collect_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
    return state


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    st = collect_all()
    print(json.dumps(st, ensure_ascii=False, indent=2))
