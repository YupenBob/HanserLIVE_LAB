#!/usr/bin/env python3
"""Chromaprint fingerprint audit: find duplicate/near-duplicate audio, incl. vlog refs."""
import base64, hashlib, json, os, subprocess, sys, tempfile, concurrent.futures, struct
from pathlib import Path
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "tools"))
sys.path.insert(0, str(Path.home()/"YoudaoCloud"/"sdk"))
from youdaocloud.auth import load_cookies
from youdaocloud.cloud import HardwareCloud
import mp3lib as m

COL = "C_CBED533B29214C5C87FCBA595670BA1D"

def fp_of(path):
    r = subprocess.run(["ffmpeg","-hide_banner","-v","error","-i",str(path),"-t","90",
                        "-ac","1","-ar","44100","-f","chromaprint","-fp_format","raw","-"],
                       capture_output=True)
    return r.stdout

def fetch_fp(url):
    tmp = tempfile.NamedTemporaryFile(delete=False).name
    try:
        subprocess.run(["curl","-sS","--max-time","60","-r","0-3145727","-o",tmp,url], capture_output=True)
        return fp_of(tmp)
    finally:
        try: os.unlink(tmp)
        except Exception: pass

def vlog_refs():
    out = {}
    for page in (1, 2):
        v = m.bili_view("BV1Gb4y1k7MX", page)
        pl = m.bili_playurl("BV1Gb4y1k7MX", v["cid"])
        a = m.pick_audio(pl)
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".m4s").name
        try:
            m.download(a["baseUrl"], Path(tmp), alts=[u for u in (a.get("backupUrl") or []) if isinstance(u,str)])
            out[str(page)] = base64.b64encode(fp_of(tmp)).decode()
            print("ref", page, v["part"][:40], len(out[str(page)]), flush=True)
        finally:
            try: os.unlink(tmp)
            except Exception: pass
    return out

def main():
    c = HardwareCloud(load_cookies())
    arts = [i for i in c.children(COL, page_size=300) if i.kind != "column"]
    def one(a):
        url = (a.raw or {}).get("audioUrl") or ""
        fp = fetch_fp(url) if url else b""
        return a.name, {"fp": base64.b64encode(fp).decode(), "dur": (a.raw or {}).get("audioDuration"), "size": a.size}
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        for name, v in ex.map(one, arts):
            out[name] = v
            if len(out) % 50 == 0:
                print("done", len(out), flush=True)
    refs = vlog_refs()
    json.dump({"files": out, "refs": refs}, open(BASE/"data/audio_fp.json","w"), ensure_ascii=False)
    print("files", len(out))

    def words(b64):
        b = base64.b64decode(b64)
        n = len(b)//4
        return struct.unpack("<%dI" % n, b[:n*4])
    W = {n: words(v["fp"]) for n, v in out.items() if v["fp"]}
    print("fingerprinted", len(W))
    # exact
    by = {}
    for n, w in W.items():
        by.setdefault(hashlib.sha1(struct.pack("<%dI" % len(w), *w[:200])).hexdigest(), []).append(n)
    dups = {k: v for k, v in by.items() if len(v) > 1}
    print("exact dup groups", len(dups))
    for k, v in sorted(dups.items(), key=lambda kv: -len(kv[1]))[:10]:
        print(len(v), v[:6])
    # near via first 300 words Hamming
    names = [n for n in W if len(W[n]) > 100]
    def sim(a, b):
        wa, wb = W[a][:300], W[b][:300]
        if not wa or not wb: return 0
        bits = 0; same = 0
        for x, y in zip(wa, wb):
            bits += 32; same += 32 - bin(x ^ y).count("1")
        return same/bits
    near = []
    for i in range(len(names)):
        for j in range(i+1, len(names)):
            s = sim(names[i], names[j])
            if s >= 0.80: near.append((round(s,3), names[i], names[j]))
    near.sort(reverse=True)
    print("near groups", len(near))
    for x in near[:20]: print(x)
    # vlog similarity
    R = {k: words(v) for k, v in refs.items()}
    for rk, rw in R.items():
        hits = []
        for n, w in W.items():
            if len(w) < 100 or not rw: continue
            bits = 0; same = 0
            for x, y in zip(rw[:300], w[:300]):
                bits += 32; same += 32 - bin(x ^ y).count("1")
            s = same/bits if bits else 0
            if s >= 0.70: hits.append((round(s,3), n))
        hits.sort(reverse=True)
        print("vlog ref", rk, "hits", len(hits), hits[:10])
    json.dump({"exact": dups, "near": near[:500]}, open(BASE/"data/fp_groups.json","w"), ensure_ascii=False)

main()
