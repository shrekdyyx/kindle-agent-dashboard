# -*- coding: utf-8 -*-
"""v3 background completion tracker: detect "running -> completed" transitions
for Orca / DSH / Antigravity between snapshots and expose them as
`recently_completed` until the owner opens that agent's screenshot page.

Rules
  Orca        : a running agent (worktree ps, state=working) disappears from the
                running set while Orca stays reachable -> completed.
  DSH         : a session that was running is no longer running and its last
                event says completed / end-seed (or it dropped out of the list).
                Sessions that ended with aborted/error are NOT counted.
  Antigravity : a RUNNING conversation while the desktop was alive becomes
                non-running (IDLE) -> completed.
Clearing
  * opening an agent's screenshot page (or /view home) -> mark_seen (owner saw it)
  * a NEW run starts for that agent (a running key that was not running before,
    or the same key starts running again) -> older unseen completions of that
    agent are retired (marked seen)
  * unseen completions expire after `ttl_s` (default 2 h)
A source that is unreachable in either the previous or the current snapshot is
skipped (no transition can be inferred).
"""
from __future__ import annotations

import threading
import time
from datetime import datetime

AGENTS = ("orca", "dsh", "antigravity")
AGENT_LABELS = {"orca": "Orca", "dsh": "DSH", "antigravity": "Antigravity"}
DEFAULT_TTL_S = 2 * 3600
DEFAULT_INTERVAL_S = 8.0


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _short(text, n: int = 46) -> str:
    s = " ".join(str(text or "").split())
    if len(s) > n:
        s = s[: n - 1].rstrip() + "…"
    return s


def extract_running(state: dict) -> dict:
    """Derive per-agent running sets {key: title} + extra data from a collect_all() state."""
    src = (state or {}).get("sources") or {}
    o = src.get("orca") or {}
    d = src.get("dsh") or {}
    a = src.get("antigravity") or {}
    out = {}

    # ---- Orca ---------------------------------------------------------------
    orca_ok = o.get("status") in ("online", "degraded")
    orca_run = {}
    if orca_ok:
        for r in o.get("running") or []:
            key = r.get("session") or "|".join(str(r.get(k, "")) for k in ("conversation", "workspace", "since"))
            who = r.get("conversation") or r.get("bot") or r.get("agent") or "Agent"
            title = _short(r.get("prompt") or r.get("task_title") or r.get("last_message") or f"{who} 的任务")
            orca_run[str(key)] = title
    out["orca"] = {"ok": orca_ok, "running": orca_run}

    # ---- DSH ------------------------------------------------------------------
    dsh_ok = d.get("status") in ("online", "degraded") and bool(d.get("app_running"))
    dsh_run = {}
    dsh_all = {}
    for s in d.get("sessions") or []:
        sid = str(s.get("id") or s.get("title") or "")
        dsh_all[sid] = s
        if dsh_ok and s.get("running"):
            dsh_run[sid] = _short(s.get("title") or "(无标题会话)", 40)
    out["dsh"] = {"ok": dsh_ok, "running": dsh_run, "completed_ok": _dsh_completed_ids(dsh_all, dsh_ok),
                  "sessions": dsh_all}

    # ---- Antigravity -----------------------------------------------------------
    anti_ok = a.get("mode") == "desktop" and a.get("status") in ("online", "degraded")
    anti_run = {}
    if anti_ok:
        for c in a.get("conversations") or []:
            if c.get("state") == "running":
                key = str(c.get("id") or c.get("title") or "")
                anti_run[key] = _short(c.get("title") or "(无标题会话)", 40)
    out["antigravity"] = {"ok": anti_ok, "running": anti_run}
    return out


def _dsh_completed_ids(dsh_all: dict, dsh_ok: bool) -> set:
    """DSH session ids whose latest state looks like a normal completion."""
    good = set()
    if not dsh_ok:
        return good
    for sid, s in dsh_all.items():
        if s.get("running"):
            continue
        reason = s.get("last_reason")
        ev = s.get("last_event")
        if reason == "completed" or ev in ("turn/end", "session/end-seed"):
            if reason in ("aborted", "error", "interrupted"):
                continue
            good.add(sid)
    return good


class CompletionTracker:
    def __init__(self, ttl_s: float = DEFAULT_TTL_S, interval_s: float = DEFAULT_INTERVAL_S):
        self.ttl_s = float(ttl_s)
        self.interval_s = float(interval_s)
        self._lock = threading.RLock()
        self._prev: dict | None = None
        self._recent: dict[str, list[dict]] = {a: [] for a in AGENTS}
        self._seq = 0
        self.polls = 0
        self.last_poll: float | None = None
        self.last_error: str | None = None
        self.started_at: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ core
    def process_snapshot(self, state: dict, now: float | None = None) -> dict:
        """Compare with the previous snapshot, record completions, return newly added events."""
        now = time.time() if now is None else float(now)
        cur = extract_running(state)
        added: list[dict] = []
        with self._lock:
            prev = self._prev
            if prev is not None:
                for agent in AGENTS:
                    p = prev.get(agent) or {}
                    c = cur.get(agent) or {}
                    if not (p.get("ok") and c.get("ok")):
                        continue
                    prev_run = p.get("running") or {}
                    cur_run = c.get("running") or {}
                    ended = [k for k in prev_run if k not in cur_run]
                    for k in ended:
                        if agent == "dsh":
                            cur_sessions = c.get("sessions") or {}
                            if k in cur_sessions and k not in (c.get("completed_ok") or set()):
                                # still listed as not running but last reason is aborted/error -> not completed
                                continue
                            # in completed_ok, or dropped out of the listed sessions -> completed
                        title = prev_run.get(k) or "(任务)"
                        # avoid duplicate unseen entry for the same key
                        if any((e["key"] == k and not e["seen"]) for e in self._recent[agent]):
                            continue
                        self._seq += 1
                        entry = {
                            "id": self._seq, "agent": agent, "key": k, "title": title,
                            "completed_at": now, "completed_at_iso": _iso(now),
                            "completed_hm": datetime.fromtimestamp(now).strftime("%H:%M"),
                            "completed_epoch": int(now), "seen": False,
                        }
                        self._recent[agent].append(entry)
                        added.append(entry)
                    # a NEW run key appeared (or completed key runs again) -> retire older unseen
                    cur_keys = set(cur_run)
                    new_keys = cur_keys - set(prev_run)
                    if new_keys:
                        for e in self._recent[agent]:
                            if not e["seen"]:
                                e["seen"] = True
                    for e in self._recent[agent]:
                        if e["key"] in cur_keys and not e["seen"]:
                            e["seen"] = True
            # expiry + drop seen entries
            for agent in AGENTS:
                keep = []
                for e in self._recent[agent]:
                    if e["seen"]:
                        continue
                    if now - e["completed_at"] > self.ttl_s:
                        continue
                    keep.append(e)
                self._recent[agent] = keep
            self._prev = cur
            self.polls += 1
            self.last_poll = now
        return {"added": added}

    # ------------------------------------------------------------- accessors
    def mark_seen(self, agent: str) -> int:
        """Owner opened this agent's screenshot page -> clear its unseen completions."""
        n = 0
        with self._lock:
            for e in self._recent.get(agent, []):
                if not e["seen"]:
                    e["seen"] = True
                    n += 1
            self._recent[agent] = [e for e in self._recent[agent] if not e["seen"]]
        return n

    def mark_all_seen(self) -> int:
        return sum(self.mark_seen(a) for a in AGENTS)

    def unseen(self, agent: str) -> list[dict]:
        with self._lock:
            return [dict(e) for e in self._recent.get(agent, []) if not e["seen"]]

    def unseen_all(self) -> dict:
        with self._lock:
            return {a: [dict(e) for e in self._recent[a] if not e["seen"]] for a in AGENTS}

    def recently_completed(self) -> dict:
        with self._lock:
            return {a: [dict(e) for e in self._recent[a]] for a in AGENTS}

    def info(self) -> dict:
        with self._lock:
            return {
                "interval_s": self.interval_s, "ttl_s": self.ttl_s, "polls": self.polls,
                "last_poll": _iso(self.last_poll) if self.last_poll else None,
                "last_error": self.last_error,
                "started_at": _iso(self.started_at) if self.started_at else None,
                "thread_alive": bool(self._thread and self._thread.is_alive()),
            }

    # ----------------------------------------------------------- background
    def start(self, collect_fn):
        """Start the daemon polling thread (every interval_s)."""
        if self._thread and self._thread.is_alive():
            return
        self.started_at = time.time()
        self._stop.clear()

        def _loop():
            # first poll right away to establish the baseline (no completions yet)
            while not self._stop.is_set():
                self.poll_once(collect_fn)
                if self._stop.wait(self.interval_s):
                    break

        self._thread = threading.Thread(target=_loop, name="v3-completion-tracker", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def poll_once(self, collect_fn) -> bool:
        try:
            state = collect_fn()
            self.process_snapshot(state)
            self.last_error = None
            return True
        except Exception as e:          # never let the daemon die
            self.last_error = f"{type(e).__name__}: {e}"[:200]
            return False


TRACKER = CompletionTracker()
