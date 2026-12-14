#!/usr/bin/env python3
"""Parallel hash of the first ~1MB audio payload of every article (dedup audit)."""
import hashlib, json, subprocess, sys, tempfile, os, concurrent.futures
from pathlib import Path
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path.home()/"YoudaoCloud"/"sdk"))
from youdaocloud.auth import load_cookies
from youdaocloud.cloud import HardwareCloud
COL = "C_CBED533B29214C5C87FCBA595670BA1D"
N = 2 * 1024 * 1024

def one(a):
    url = (a.raw or {}).get("audioUrl") or ""
    tmp = tempfile.NamedTemporaryFile(delete=False).name
    try:
        subprocess.run(["curl","-sS","--max-time","20","-r",f"0-{N-1}","-o",tmp,url],
                       capture_output=True)
        b = open(tmp,"rb").read()
    except Exception:
        b = b""
    finally:
        try: os.unlink(tmp)
        except Exception: pass
    off = 0
    if b[:3] == b"ID3" and len(b) >= 10:
        off = ((b[6]&0x7F)<<21 | (b[7]&0x7F)<<14 | (b[8]&0x7F)<<7 | (b[9]&0x7F)) + 10
    payload = b[off:off+1024*1024]
    h = hashlib.sha256(payload).hexdigest() if len(payload) > 10000 else "short"
    return a.name, {"hash": h, "size": a.size}

c = HardwareCloud(load_cookies())
arts = [i for i in c.children(COL, page_size=300) if i.kind != "column"]
out = {}
with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
    for name, v in ex.map(one, arts):
        out[name] = v
groups = {}
for name, v in out.items():
    groups.setdefault(v["hash"], []).append(name)
dups = {h: v for h, v in groups.items() if len(v) > 1 and h != "short"}
print("files", len(out), "unique", len(groups), "dup groups", len(dups), "short", sum(1 for v in out.values() if v["hash"]=="short"))
for h, v in sorted(dups.items(), key=lambda kv: -len(kv[1]))[:10]:
    print(len(v), v[:8])
json.dump({"files": out, "dups": dups}, open(BASE/"data/dedup_audit.json","w"), ensure_ascii=False, indent=1)
