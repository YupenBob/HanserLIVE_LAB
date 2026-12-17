#!/usr/bin/env python3
"""Chromaprint of a 60s segment from ~40% into each MP3 (skip intro silence)."""
import base64, json, subprocess, sys, tempfile, os, concurrent.futures
from pathlib import Path
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path.home()/"YoudaoCloud"/"sdk"))
from youdaocloud.auth import load_cookies
from youdaocloud.cloud import HardwareCloud
COL = "C_CBED533B29214C5C87FCBA595670BA1D"
cache = json.load(open(BASE/"data/audio_fp.json"))["files"]  # has dur/size

def fp_seg(path):
    r = subprocess.run(["ffmpeg","-hide_banner","-v","error","-i",path,"-t","60",
                        "-ac","1","-ar","44100","-f","chromaprint","-fp_format","raw","-"],
                       capture_output=True)
    return r.stdout

def one(a):
    raw = a.raw or {}
    size = int(raw.get("audioSize") or a.size or 0)
    dur = float(raw.get("audioDuration") or (cache.get(a.name,{}) or {}).get("dur") or 0)
    if not size or not dur:
        return a.name, {"fp": "", "seg": 0, "size": size, "dur": dur}
    off = int(size * 0.40)
    end = min(off + 3*1024*1024 - 1, size - 1)
    tmp = tempfile.NamedTemporaryFile(delete=False).name
    try:
        subprocess.run(["curl","-sS","--max-time","60","-r",f"{off}-{end}","-o",tmp,
                        (raw.get("audioUrl") or "")], capture_output=True)
        b = fp_seg(tmp)
    finally:
        try: os.unlink(tmp)
        except Exception: pass
    return a.name, {"fp": base64.b64encode(b).decode(), "seg": off, "size": size, "dur": dur}

c = HardwareCloud(load_cookies())
arts = [i for i in c.children(COL, page_size=300) if i.kind != "column"]
out = {}
with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
    for name, v in ex.map(one, arts):
        out[name] = v
        if len(out) % 50 == 0:
            print("done", len(out), flush=True)
json.dump(out, open(BASE/"data/audio_fp_mid.json","w"), ensure_ascii=False)
print("files", len(out), "nonempty fp", sum(1 for v in out.values() if v["fp"]))
