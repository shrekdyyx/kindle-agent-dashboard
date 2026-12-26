# -*- coding: utf-8 -*-
"""v3 offline tests for the completion tracker + home card priority + renderer.

Feeds synthetic snapshots (shaped exactly like collectors.collect_all()) into
v3_tracker.CompletionTracker and checks every rule from the v3 task:
  * running -> completed for Orca / DSH / Antigravity produces unseen entries
  * DSH aborted/error endings are NOT counted as completed
  * cards: 待你处理 > √ 刚完成 > 运行中 > 空闲/未运行, line format "√ 刚完成 HH:MM · <task>"
  * opening the card (mark_seen) clears it
  * a new run starting for that agent retires older unseen completions
  * unseen entries expire after ttl
Also renders evidence/v3_home_completed.png (600x800, mode L) from a REAL
collect_all() snapshot whose running sets are replaced by simulated ones.
"""
from __future__ import annotations

import copy
import os
import sys
import time

import collectors
import v2_render
import v3_tracker
from v3_tracker import CompletionTracker

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "evidence")
os.makedirs(OUT, exist_ok=True)
results: list[tuple[bool, str]] = []


def check(cond, msg):
    results.append((bool(cond), msg))
    print(("PASS " if cond else "FAIL ") + msg)


def base_state():
    """Real collector snapshot; used as a structural template."""
    return collectors.collect_all()


def set_state(st, orca_running=None, orca_ok=True, dsh_running=None, dsh_listed=None,
              dsh_ok=True, anti_running=None, anti_desktop=True, orca_pending=None):
    """Modify a real state dict into a deterministic test scenario.
    running args: list of (key, title) / dict key->title."""
    st = copy.deepcopy(st)
    o = st["sources"]["orca"]
    o["status"] = "online" if orca_ok else "error"
    o["error"] = None if orca_ok else "simulated error"
    o["bots"] = o.get("bots") if orca_ok else []
    o["running"] = []
    for k, title in (orca_running or {}).items() if isinstance(orca_running, dict) else (orca_running or []):
        o["running"].append({"session": k, "conversation": title.split("·")[0].strip(), "workspace": "ws",
                             "agent": "opencode", "state": "working", "prompt": title, "task_title": title,
                             "last_message": "", "updated_at": "2026-12-27T00:00:00+08:00"})
    o["needs_you"] = [{"bot": "A", "number": 6, "title": "示例待办", "question": "?"}] if orca_pending else []
    o["blocked"] = []

    d = st["sources"]["dsh"]
    d["status"] = "online" if dsh_ok else "error"
    d["error"] = None if dsh_ok else "simulated error"
    d["app_running"] = bool(dsh_ok)
    sess = []
    for k, title in (dsh_running or {}).items() if isinstance(dsh_running, dict) else (dsh_running or []):
        sess.append({"id": k, "title": title, "state": "running", "running": True, "turns": 5,
                     "last_event": "turn/start", "last_reason": None, "last_active": "2026-12-27T00:00:00+08:00"})
    for rec in (dsh_listed or []):
        sess.append(rec)
    d["sessions"] = sess
    d["running_count"] = sum(1 for s in sess if s.get("running"))

    a = st["sources"]["antigravity"]
    a["mode"] = "desktop" if anti_desktop else "none"
    a["status"] = "online" if (anti_desktop and dsh_ok) else ("offline" if not anti_desktop else "error")
    a["desktop_running"] = bool(anti_desktop)
    convs = []
    for k, title in (anti_running or {}).items() if isinstance(anti_running, dict) else (anti_running or []):
        convs.append({"id": k, "title": title, "state": "running", "steps": 12, "last_active": "2026-12-27T00:00:00+08:00"})
    a["conversations"] = convs
    a["running_count"] = sum(1 for c in convs if c.get("state") == "running")
    return st


def cards_by_key(st, tracker):
    return {c["key"]: c for c in __import__("v2_session").build_cards(st, tracker.unseen_all())}


def main():
    now = time.time()
    t = CompletionTracker(ttl_s=7200)

    # ---- 1) baseline: everything idle ----------------------------------------
    s0 = set_state(base_state())
    t.process_snapshot(s0, now - 100)
    check(all(not t.unseen(a) for a in v3_tracker.AGENTS), "baseline idle snapshot -> no completions")

    # ---- 2) all three start running -> no completions yet ---------------------
    s1 = set_state(base_state(),
                   orca_running=[("orca-A", "O · 整理 Kindle 看板文档")],
                   dsh_running={"dsh-1": "重构渲染管线"},
                   anti_running={"anti-1": "Antigravity 修 Bug"})
    t.process_snapshot(s1, now - 90)
    check(all(not t.unseen(a) for a in v3_tracker.AGENTS), "running snapshot after idle -> no completions (only new runs)")
    c = cards_by_key(s1, t)
    check(c["orca"]["badge"] == "运行中" and c["dsh"]["badge"] == "运行中" and c["antigravity"]["badge"] == "运行中",
          "cards show 运行中 while all three run")

    # ---- 3) all three finish -> 3 completions --------------------------------
    s2 = set_state(base_state(),
                   orca_running=[],
                   dsh_running={},
                   dsh_listed=[{"id": "dsh-1", "title": "重构渲染管线", "state": "idle", "running": False, "turns": 7,
                                "last_event": "turn/end", "last_reason": "completed", "last_active": "2026-12-27T00:00:00+08:00"}],
                   anti_running={})
    # Antigravity: desktop still running/idle; conversation list now shows anti-1 as idle in the DB view
    s2["sources"]["antigravity"]["conversations"] = [{"id": "anti-1", "title": "Antigravity 修 Bug", "state": "idle",
                                                      "steps": 20, "last_active": "2026-12-27T00:00:00+08:00"}]
    s2["sources"]["antigravity"]["running_count"] = 0
    added = t.process_snapshot(s2, now)
    added_agents = sorted(e["agent"] for e in added["added"])
    check(added_agents == ["antigravity", "dsh", "orca"], f"running->completed adds 3 completions: {added_agents}")
    u = t.unseen_all()
    check(u["orca"] and u["orca"][0]["title"].startswith("O · 整理 Kindle 看板文档"), f"orca completion title kept: {u['orca'][0]['title'] if u['orca'] else None}")
    check(u["dsh"] and u["dsh"][0]["title"] == "重构渲染管线", "dsh completion title kept")
    check(u["antigravity"] and u["antigravity"][0]["title"] == "Antigravity 修 Bug", "antigravity completion title kept")
    c = cards_by_key(s2, t)
    check(c["orca"]["badge"] == "√ 刚完成" and c["dsh"]["badge"] == "√ 刚完成" and c["antigravity"]["badge"] == "√ 刚完成",
          "home cards show badge '√ 刚完成' for all three")
    hm = time.strftime("%H:%M", time.localtime(now))
    check(c["orca"]["lines"][0].startswith(f"√ 刚完成 {hm} · "), f"card line format '√ 刚完成 HH:MM · <task>': {c['orca']['lines'][0]!r}")
    check(c["dsh"]["lines"][0] == f"√ 刚完成 {hm} · 重构渲染管线", f"dsh card line: {c['dsh']['lines'][0]!r}")

    # ---- evidence: simulated completed home page from the real snapshot -------
    png = v2_render.render_home({"running_total": 0, "pending_total": 0},
                                [c["orca"], c["dsh"], c["antigravity"]])
    p = os.path.join(OUT, "v3_home_completed.png")
    with open(p, "wb") as f:
        f.write(png)
    print(f"wrote {p} ({len(png)} bytes)")

    # ---- 4) priority: 待你处理 > √ 刚完成 --------------------------------------
    s_pending = set_state(s2, orca_pending=True)
    cp = cards_by_key(s_pending, t)
    check(cp["orca"]["badge"] == "待你处理", "priority: Orca with needs_you + unseen completion -> badge 待你处理")
    check(cp["orca"]["lines"][0].startswith("[A#6]"), f"pending line first: {cp['orca']['lines'][0]!r}")
    check(any(l.startswith("√ 刚完成") for l in cp["orca"]["lines"]), f"completion line still included second: {cp['orca']['lines']}")

    # ---- 5) opening a card clears only that agent --------------------------------
    n = t.mark_seen("orca")
    check(n == 1 and not t.unseen("orca") and len(t.unseen("dsh")) == 1 and len(t.unseen("antigravity")) == 1,
          "mark_seen('orca') clears only Orca's 刚完成")
    c = cards_by_key(s_pending, t)
    check(c["orca"]["badge"] == "待你处理" and not any(l.startswith("√ 刚完成") for l in c["orca"]["lines"]),
          "after opening Orca card its √ 刚完成 line disappears")

    # ---- 6) new run retires older unseen completions of that agent ----------------
    s3 = set_state(s2,
                   orca_running=[("orca-A", "O · 新一轮任务")],
                   dsh_running={}, dsh_listed=s2["sources"]["dsh"]["sessions"],
                   anti_running={})
    s3["sources"]["antigravity"]["conversations"] = s2["sources"]["antigravity"]["conversations"]
    added = t.process_snapshot(s3, now + 5)
    check("orca" not in [e["agent"] for e in added["added"]], "starting new Orca run is not a completion")
    check(not t.unseen("dsh"), "new Orca run retires DSH's unseen completion? (no)") if False else None
    check(len(t.unseen("dsh")) == 1 and len(t.unseen("antigravity")) == 1, "new Orca run does NOT clear other agents' completions")
    c = cards_by_key(s3, t)
    check(c["orca"]["badge"] == "运行中", "Orca back to 运行中 after a new run starts")
    # a new DSH run starts -> DSH's old unseen completion is retired
    s4 = set_state(s3,
                   orca_running=[("orca-A", "O · 新一轮任务")],
                   dsh_running={"dsh-2": "新的 DSH 会话"},
                   dsh_listed=[{"id": "dsh-1", "title": "重构渲染管线", "state": "idle", "running": False, "turns": 7,
                                "last_event": "turn/end", "last_reason": "completed", "last_active": "2026-12-27T00:00:00+08:00"}],
                   anti_running={})
    s4["sources"]["antigravity"]["conversations"] = s2["sources"]["antigravity"]["conversations"]
    t.process_snapshot(s4, now + 10)
    check(not t.unseen("dsh"), "DSH new run starts -> its old unseen completion retired")
    check(len(t.unseen("antigravity")) == 1, "Antigravity's unseen completion still pending")
    c = cards_by_key(s4, t)
    check(c["dsh"]["badge"] == "运行中" and c["antigravity"]["badge"] == "√ 刚完成", "cards: DSH 运行中, Antigravity still √ 刚完成")

    # ---- 7) DSH aborted/error is NOT a completion ---------------------------------
    t2 = CompletionTracker(ttl_s=7200)
    a0 = set_state(base_state(), dsh_running={"dsh-X": "会失败的任务"})
    t2.process_snapshot(a0, now)
    a1 = set_state(base_state(), dsh_running={},
                   dsh_listed=[{"id": "dsh-X", "title": "会失败的任务", "state": "idle", "running": False, "turns": 3,
                                "last_event": "turn/end", "last_reason": "aborted", "last_active": "2026-12-27T00:00:00+08:00"}])
    added = t2.process_snapshot(a1, now + 8)
    check(not t2.unseen("dsh") and not added["added"], "DSH session ended with aborted/error -> NOT counted as 刚完成")

    # ---- 8) source unreachable -> no false completions -----------------------------
    t3 = CompletionTracker(ttl_s=7200)
    b0 = set_state(base_state(), orca_running=[("orca-B", "B 任务")])
    t3.process_snapshot(b0, now)
    b1 = set_state(base_state(), orca_running=[], orca_ok=False)
    added = t3.process_snapshot(b1, now + 8)
    check(not added["added"], "Orca unreachable (error) -> running->unknown does NOT create a completion")

    # ---- 9) expiry after ttl ---------------------------------------------------------
    t4 = CompletionTracker(ttl_s=60)
    c0 = set_state(base_state(), anti_running={"anti-T": "TTL 测试"})
    t4.process_snapshot(c0, now)
    c1 = set_state(base_state(), anti_running={})
    c1["sources"]["antigravity"]["conversations"] = [{"id": "anti-T", "title": "TTL 测试", "state": "idle", "steps": 3, "last_active": "2026-12-27T00:00:00+08:00"}]
    t4.process_snapshot(c1, now + 5)
    check(len(t4.unseen("antigravity")) == 1, "unseen completion present right after finish")
    t4.process_snapshot(c1, now + 5 + 61)
    check(not t4.unseen("antigravity"), "unseen completion expires after ttl (60s)")

    ok = all(r[0] for r in results)
    print(f"=== v3 tracker tests: {sum(1 for r in results if r[0])}/{len(results)} passed -> {'ALL PASS' if ok else 'SOME FAILED'} ===")
    lines = [("PASS " if a else "FAIL ") + m for a, m in results] + [f"=== {'ALL PASS' if ok else 'SOME FAILED'} ==="]
    with open(os.path.join(OUT, "v3_tracker_test.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
