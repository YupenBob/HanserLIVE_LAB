#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Transcribe >4h MP3s by splitting them into <4h parts, then merge timestamps.

The cloud ASR rejects/empties anything longer than ~4h, so for each long stream:
  download mp3 from Youdao -> split with ffmpeg (copy) -> upload parts to a temp
  column -> subtitle/make per part -> poll -> fetch -> merge (offset by part
  durations) -> save output/asr/<date>.lrc -> delete temp parts/column.

Run with the venv python:
    ~/YoudaoCloud/.venv/bin/python tools/asr_split.py --limit 5
"""
from __future__ import annotations

import argparse
import json
import os
import zlib
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path.home() / "YoudaoCloud" / "sdk"))
sys.path.insert(0, str(BASE / "tools"))
from youdaocloud.auth import load_cookies        # noqa: E402
from youdaocloud.cloud import HardwareCloud       # noqa: E402
import mp3lib as m                                # noqa: E402

COLUMN = os.environ.get("YDC_COLUMN", "C_CBED533B29214C5C87FCBA595670BA1D")
OUT = BASE / "output/asr"
WORK = Path("/var/tmp/asr_split")
LIMIT = 13500          # 3.75h per part, safely under ~4h
LOG = BASE / "logs/mp3/asr_split.log"


def log(*a):
    line = time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def dur(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--wait", type=int, default=900)
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--shards", type=int, default=1)
    ap.add_argument("--dates", default="")
    args = ap.parse_args(argv)
    c = HardwareCloud(load_cookies())
    arts = [i for i in c.children(COLUMN, page_size=300) if i.kind != "column"]
    long_arts = [a for a in arts if ((a.raw or {}).get("audioDuration") or 0) > LIMIT + 300
                 and (a.raw or {}).get("lrcStatus") == 0]
    want = {d.strip() for d in (args.dates or "").split(",") if d.strip()}
    if want:
        long_arts = [a for a in long_arts if a.name.replace(".mp3", "") in want]
    if args.shards > 1:
        long_arts = [a for a in long_arts
                     if (zlib.crc32(a.name.encode()) % args.shards) == args.shard]
    log("long pending", len(long_arts))
    if not long_arts:
        return
    tmpcol = None
    try:
        r = c.create_column("hanser_ASR_TMP")
        tmpcol = str(r.get("columnKey") or r.get("key"))
        log("temp column", tmpcol)
    except Exception as e:
        log("temp column exists/err", repr(e)[:100])
        for it in c.children("", page_size=200):
            if it.kind == "column" and it.name == "hanser_ASR_TMP":
                tmpcol = it.key
    done = 0
    for a in long_arts:
        if args.limit and done >= args.limit:
            break
        date = a.name.replace(".mp3", "")
        dest = OUT / f"{date}.lrc"
        if dest.exists() and dest.stat().st_size > 200:
            continue
        WORK.mkdir(parents=True, exist_ok=True)
        src = WORK / f"{date}.mp3"
        try:
            log("download", date, (a.raw or {}).get("audioDuration"))
            m.download((a.raw or {}).get("audioUrl"), src)
            total = dur(src)
            n = max(2, int(total // LIMIT) + 1)
            seg = int(total / n) + 1
            pattern = str(WORK / f"{date}_p%02d.mp3")
            r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-c", "copy",
                                "-f", "segment", "-segment_time", str(seg),
                                "-reset_timestamps", "1", pattern],
                               capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError(r.stderr[-200:])
            parts = sorted(WORK.glob(f"{date}_p*.mp3"))
            log("parts", len(parts), [round(dur(p) / 60) for p in parts])
            tasks = []
            for p in parts:
                title = p.name
                # upload with a title we can map back
                resp = m.upload_file(p, tmpcol, "audio/mpeg")
                first = (resp.get("data", {}).get("list") or [{}])[0]
                key = first.get("articleKey")
                if not key:
                    raise RuntimeError(f"upload {title}: {resp}")
                tasks.append({"file": p, "key": key})
            for t in tasks:
                c._auto("POST", "/cloud/file/subtitle/make",
                        form={"articleKey": t["key"], "columnKey": tmpcol,
                              "langType": "zh-CHS", "translate": 0,
                              "isCheckSign": "false", "product": "apollo"})
            # poll
            deadline = time.time() + args.wait
            state = {t["key"]: False for t in tasks}
            while not all(state.values()) and time.time() < deadline:
                time.sleep(30)
                for it in c.children(tmpcol, page_size=100):
                    if it.key in state and (it.raw or {}).get("lrcStatus") == 1:
                        state[it.key] = True
            merged = []
            offset = 0.0
            for t in tasks:
                d = c._auto("GET", "/cloud/subtitle/detail",
                            params={"articleKey": t["key"], "columnKey": tmpcol,
                                    "product": "apollo"})
                subs = (d or {}).get("subtitleList") or []
                for s in subs:
                    s["startTs"] = int(s.get("startTs", 0) + offset * 1000)
                    s["endTs"] = int(s.get("endTs", 0) + offset * 1000)
                merged += subs
                offset += dur(t["file"])
            json.dump({"article": {"articleKey": a.key}, "subtitleList": merged},
                      open(OUT / f"{date}.json", "w", encoding="utf-8"),
                      ensure_ascii=False, indent=1)
            def line(s):
                mm, ss = divmod(int(s.get("startTs", 0)) // 1000, 60)
                return f"[{mm:02d}:{ss:02d}]" + (s.get("data") or {}).get("text", "").strip()
            (OUT / f"{date}.lrc").write_text(
                "\n".join(line(s) for s in merged if (s.get("data") or {}).get("text")) + "\n",
                encoding="utf-8")
            log("saved", date, len(merged))
            done += 1
            # cleanup temp articles
            try:
                c.delete(article_keys=[t["key"] for t in tasks], current_column=tmpcol)
            except Exception as e:
                log("cleanup err", repr(e)[:80])
            for p in parts:
                p.unlink(missing_ok=True)
            src.unlink(missing_ok=True)
        except Exception as e:
            log("FAILED", date, repr(e)[:200])
            src.unlink(missing_ok=True)
    log("done", done)


if __name__ == "__main__":
    main()
