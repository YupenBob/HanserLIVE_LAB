#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Youdao Cloud ASR ("制作字幕") driver for the MP3 archive column.

Run with the YoudaoCloud venv so the signed API is available:

    ~/YoudaoCloud/.venv/bin/python tools/ydc_asr.py status
    ~/YoudaoCloud/.venv/bin/python tools/ydc_asr.py submit --limit 3 --lang zh-CHS
    ~/YoudaoCloud/.venv/bin/python tools/ydc_asr.py poll
    ~/YoudaoCloud/.venv/bin/python tools/ydc_asr.py fetch --limit 5
    ~/YoudaoCloud/.venv/bin/python tools/ydc_asr.py report

Artifacts: data/asr/tasks.json (submitted tasks), output/asr/<date>.json and
output/asr/<date>.lrc (transcript + LRC).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path.home() / "YoudaoCloud" / "sdk"))

from youdaocloud.auth import load_cookies          # noqa: E402
from youdaocloud.cloud import HardwareCloud        # noqa: E402

COLUMN = os.environ.get("YDC_COLUMN", "C_CBED533B29214C5C87FCBA595670BA1D")
DATA = BASE / "data/asr"
OUT = BASE / "output/asr"
TASKS = DATA / "tasks.json"


def cloud() -> HardwareCloud:
    return HardwareCloud(load_cookies())


def articles(c: HardwareCloud) -> list[dict]:
    out = []
    for it in c.children(COLUMN, page_size=200):
        if it.kind == "column":
            continue
        raw = it.raw or {}
        out.append({
            "key": it.key, "title": it.name, "size": it.size,
            "duration": raw.get("audioDuration"), "lrc": raw.get("lrcStatus"),
        })
    return out


def load_tasks() -> dict:
    if TASKS.exists():
        return json.load(open(TASKS, encoding="utf-8"))
    return {}


def save_tasks(d: dict):
    DATA.mkdir(parents=True, exist_ok=True)
    json.dump(d, open(TASKS, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def cmd_status(args):
    c = cloud()
    arts = articles(c)
    done = sum(1 for a in arts if a["lrc"] == 1)
    print(f"articles {len(arts)} | lrc done {done} | pending {len(arts)-done}")
    print(f"total duration {round(sum(a['duration'] or 0 for a in arts)/3600,1)} h")
    for a in arts[:5]:
        print(" ", a["title"], a["lrc"], a["duration"])
    try:
        tl = c._auto("GET", "/cloud/subtitle/taskList", params={"type": "all"})
        print("tasks:", len(tl) if isinstance(tl, list) else tl)
    except Exception as e:
        print("taskList error:", e)


def cmd_submit(args):
    c = cloud()
    arts = [a for a in articles(c) if a["lrc"] == 0]
    if args.max_duration:
        arts = [a for a in arts if (a.get("duration") or 0) <= args.max_duration]
    want = set(d.strip() for d in (args.dates or "").split(",") if d.strip())
    if want:
        arts = [a for a in arts if a["title"].replace(".mp3", "") in want]
    tasks = load_tasks()
    n = 0
    for a in arts:
        if args.limit and n >= args.limit:
            break
        if a["key"] in tasks and tasks[a["key"]].get("status") in ("submitted", "done"):
            continue
        form = {
            "articleKey": a["key"], "columnKey": COLUMN,
            "langType": args.lang, "translate": 0,
            "isCheckSign": "false", "product": "apollo",
        }
        try:
            r = c._auto("POST", "/cloud/file/subtitle/make", form=form)
            tid = (r or {}).get("taskId") if isinstance(r, dict) else None
            tasks[a["key"]] = {"title": a["title"], "taskId": tid, "status": "submitted",
                               "submitted": int(time.time()), "lang": args.lang}
            print("submitted", a["title"], "task", tid)
            n += 1
        except Exception as e:
            print("FAILED", a["title"], repr(e))
            tasks[a["key"]] = {"title": a["title"], "status": "error", "error": str(e)[:200]}
        save_tasks(tasks)
        time.sleep(args.sleep)
    print("submitted", n)


def cmd_poll(args):
    c = cloud()
    tasks = load_tasks()
    try:
        tl = c._auto("GET", "/cloud/subtitle/taskList", params={"type": "all"})
    except Exception as e:
        print("taskList error:", e)
        return
    by_key = {t.get("articleKey"): t for t in (tl or []) if isinstance(t, dict)}
    done = 0
    for k, v in tasks.items():
        t = by_key.get(k)
        if t:
            v["status"] = "done" if t.get("status") == 1 else "running" if t.get("status") == 0 else "failed"
            v["lrcStatus"] = t.get("lrcStatus")
            v["msg"] = t.get("msg")
            if v["status"] == "done":
                done += 1
    save_tasks(tasks)
    print("tasks tracked", len(tasks), "done", done)


def _lrc_line(ts: int, text: str) -> str:
    m, s = divmod(int(ts) // 1000, 60)
    return f"[{m:02d}:{s:02d}]{text}"


def cmd_fetch(args):
    c = cloud()
    arts = {a["key"]: a for a in articles(c)}
    tasks = load_tasks()
    OUT.mkdir(parents=True, exist_ok=True)
    n = 0
    want = set(d.strip() for d in (getattr(args, "dates", "") or "").split(",") if d.strip())
    for k, v in tasks.items():
        if args.limit and n >= args.limit:
            break
        if want and str(v.get("title", "")).replace(".mp3", "") not in want:
            continue
        a = arts.get(k)
        if not a or a["lrc"] != 1:
            continue
        date = a["title"].replace(".mp3", "")
        dest = OUT / f"{date}.json"
        if dest.exists() and not args.force:
            continue
        try:
            d = c._auto("GET", "/cloud/subtitle/detail",
                        params={"articleKey": k, "columnKey": COLUMN, "product": "apollo"})
            subs = (d or {}).get("subtitleList") or []
            json.dump(d, open(dest, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            lines = [_lrc_line(s.get("startTs", 0), (s.get("data") or {}).get("text", "").strip())
                     for s in subs if (s.get("data") or {}).get("text")]
            (OUT / f"{date}.lrc").write_text("\n".join(lines) + "\n", encoding="utf-8")
            print("fetched", date, len(subs), "lines")
            n += 1
        except Exception as e:
            print("fetch failed", date, repr(e))
        time.sleep(args.sleep)
    print("fetched", n)


def cmd_report(args):
    tasks = load_tasks()
    from collections import Counter
    print(Counter(v.get("status") for v in tasks.values()))
    if OUT.exists():
        files = list(OUT.glob("*.json"))
        print("saved transcripts", len(files))


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(func=cmd_status)
    p = sub.add_parser("submit")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--lang", default="zh-CHS")
    p.add_argument("--sleep", type=float, default=3)
    p.add_argument("--dates", default="")
    p.add_argument("--max-duration", type=int, default=0)
    p.set_defaults(func=cmd_submit)
    p = sub.add_parser("poll")
    p.set_defaults(func=cmd_poll)
    p = sub.add_parser("fetch")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--sleep", type=float, default=2)
    p.add_argument("--force", action="store_true")
    p.add_argument("--dates", default="")
    p.set_defaults(func=cmd_fetch)
    sub.add_parser("report").set_defaults(func=cmd_report)
    a = ap.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
