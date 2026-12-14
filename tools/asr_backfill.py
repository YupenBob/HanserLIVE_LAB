#!/usr/bin/env python3
"""Upload local merged LRC back to articles that still have lrcStatus=0."""
import re, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path.home()/"YoudaoCloud"/"sdk"))
from youdaocloud.auth import load_cookies
from youdaocloud.cloud import HardwareCloud
COL = "C_CBED533B29214C5C87FCBA595670BA1D"
OUT = Path(__file__).resolve().parent.parent/"output/asr"
c = HardwareCloud(load_cookies())
arts = {i.name: i for i in c.children(COL, page_size=300) if i.kind != "column"}
cookies = "; ".join(f"{k}={v}" for k, v in c.cookies.items())
todo = [(n, a) for n, a in arts.items() if (a.raw or {}).get("lrcStatus") == 0
        and (OUT/f"{n.replace('.mp3','')}.lrc").exists()]
print("to backfill", len(todo))
ok = 0
for name, a in todo:
    src = OUT/f"{name.replace('.mp3','')}.lrc"
    lines = []
    for l in src.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\[(\d+):(\d+)\](.*)", l)
        if m:
            lines.append(f"[{int(m.group(1)):02d}:{int(m.group(2)):02d}.00]{m.group(3)}")
    if not lines:
        continue
    tmp = Path("/tmp/backfill.lrc"); tmp.write_text("\n".join(lines)+"\n", encoding="utf-8")
    cmd = ["curl","-sS","--max-time","120","-b",cookies,
           "-F",f"nosFiles=@{tmp};type=text/plain",
           "-F",f"articleKeys={a.key}","-F",f"columnKey={COL}","-F","product=apollo",
           "https://hardware-cloud-disk.youdao.com/cloud/file/batchUploadLRC"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if '"status":0' in r.stdout or '"articleKey":"A_' in r.stdout:
        ok += 1
    else:
        print("fail", name, r.stdout[:120])
    time.sleep(0.5)
print("backfilled", ok)
