#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Re-run ASR tasks that finished with an empty LRC (cloud overload).

Run with the venv python:
    ~/YoudaoCloud/.venv/bin/python tools/asr_retry.py --wave 12 --rounds 3

For each article whose lrcStatus=1 but encryptLrc is tiny:
  deleteLrc -> subtitle/make -> wait -> check subtitleList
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
from youdaocloud.auth import load_cookies      # noqa: E402
from youdaocloud.cloud import HardwareCloud     # noqa: E402

COLUMN = os.environ.get("YDC_COLUMN", "C_CBED533B29214C5C87FCBA595670BA1D")
OUT = BASE / "output/asr"
LOG = BASE / "logs/mp3/asr_retry.log"


def log(*a):
    line = time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def lrc_text(c, key):
    try:
        d = c._auto("GET", "/cloud/subtitle/detail",
                    params={"articleKey": key, "columnKey": COLUMN, "product": "apollo"})
        return (d or {}).get("subtitleList") or []
    except Exception:
        return []


def save(c, name, key, subs):
    date = name.replace(".mp3", "")
    OUT.mkdir(parents=True, exist_ok=True)
    json.dump({"article": {"articleKey": key}, "subtitleList": subs},
              open(OUT / f"{date}.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    def line(s):
        m, sec = divmod(int(s.get("startTs", 0)) // 1000, 60)
        return f"[{m:02d}:{sec:02d}]" + (s.get("data") or {}).get("text", "").strip()
    (OUT / f"{date}.lrc").write_text(
        "\n".join(line(s) for s in subs if (s.get("data") or {}).get("text")) + "\n",
        encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--wave", type=int, default=12)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--wait", type=int, default=420, help="seconds to wait per wave")
    args = ap.parse_args(argv)
    c = HardwareCloud(load_cookies())

    arts = {i.name: i for i in c.children(COLUMN, page_size=300) if i.kind != "column"}
    log("articles", len(arts))
    for rnd in range(1, args.rounds + 1):
        need = []
        for name, it in arts.items():
            if (it.raw or {}).get("lrcStatus") != 1:
                continue
            # cheap check: existing local file
            f = OUT / name.replace(".mp3", ".lrc")
            if f.exists() and f.stat().st_size > 200:
                continue
            need.append((name, it))
        log(f"round {rnd}: empty/missing {len(need)}")
        if not need:
            break
        for i in range(0, len(need), args.wave):
            chunk = need[i:i + args.wave]
            for name, it in chunk:
                try:
                    c._auto("POST", "/cloud/article/deleteLrc",
                            form={"articleKey": it.key, "columnKey": COLUMN,
                                  "isCheckSign": "false", "product": "apollo"})
                    c._auto("POST", "/cloud/file/subtitle/make",
                            form={"articleKey": it.key, "columnKey": COLUMN,
                                  "langType": "zh-CHS", "translate": 0,
                                  "isCheckSign": "false", "product": "apollo"})
                except Exception as e:
                    log("submit fail", name, repr(e)[:80])
                time.sleep(1.5)
            wait_until = time.time() + args.wait
            pending = [n for n, _ in chunk]
            while pending and time.time() < wait_until:
                time.sleep(30)
                still = []
                for name, it in chunk:
                    if name not in pending:
                        continue
                    try:
                        cur = next(x for x in c.children(COLUMN, page_size=300)
                                   if x.name == name)
                        if (cur.raw or {}).get("lrcStatus") == 1:
                            subs = lrc_text(c, cur.key)
                            if subs:
                                save(c, name, cur.key, subs)
                                log("ok", name, len(subs))
                                pending.remove(name)
                            else:
                                log("still empty", name)
                                pending.remove(name)
                        else:
                            still.append(name)
                    except StopIteration:
                        pending.remove(name)
                    except Exception:
                        still.append(name)
                pending = still
            log(f"wave done, unsaved {len(pending)}")
    log("finished")


if __name__ == "__main__":
    main()
