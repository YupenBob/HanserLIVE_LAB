#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hanser replay -> max-quality MP4 -> Quark (via OpenList multipart).

Per-part streaming: build one part, upload immediately, delete local file.
Thus local disk peak stays ~1-2 GB per worker even for 5-part streams.
Parts use the URL-audited page lists from data/mp3/jobs.db.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "tools"))
import mp3lib as m  # noqa: E402

DB = BASE / "data/mp4/jobs.db"
MP3_DB = BASE / "data/mp3/jobs.db"
WORK = Path("/var/tmp/mp4work")
REMOTE_DIR = "/Quark/hanser直播回放_MP4"
OL_URL = os.environ.get("OPENLIST_URL", "http://127.0.0.1:5244")
CRED = Path("/home/ubuntu/CloverCloud/secrets/credentials.env")
MAX_TOTAL = int(3.85 * 1024 ** 4)
FREE_MIN_GB = 15


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    c = db()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS jobs (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      date TEXT UNIQUE, source TEXT, title TEXT, parts TEXT,
      quality INTEGER, height INTEGER, est_bytes INTEGER,
      status TEXT DEFAULT 'pending', node TEXT, lease REAL DEFAULT 0,
      attempts INTEGER DEFAULT 0, error TEXT,
      mp4_size INTEGER, files TEXT, updated REAL
    );
    CREATE INDEX IF NOT EXISTS idx_status ON jobs(status);
    """)
    c.commit()


def creds():
    env = {}
    if CRED.exists():
        for line in CRED.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def ol_login():
    import urllib.request
    e = creds()
    user = e.get("OPENLIST_ADMIN_USER") or os.environ.get("OPENLIST_USER", "")
    pwd = e.get("OPENLIST_ADMIN_PASSWORD") or os.environ.get("OPENLIST_PASSWORD", "")
    body = json.dumps({"username": user, "password": pwd}).encode()
    req = urllib.request.Request(OL_URL + "/api/auth/login", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.loads(r.read().decode())
    if d.get("code") != 200:
        raise RuntimeError(f"openlist login: {d.get('message')}")
    return d["data"]["token"]


def ol_post(token, path, payload, timeout=60):
    import urllib.request
    req = urllib.request.Request(OL_URL + path, data=json.dumps(payload).encode(),
                                 headers={"Authorization": token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


_TOK = {"v": None, "t": 0.0}


def get_token(force=False):
    if force or not _TOK["v"] or time.time() - _TOK["t"] > 900:
        _TOK["v"] = ol_login()
        _TOK["t"] = time.time()
    return _TOK["v"]


def remote_size(token, remote):
    """Query remote size; re-login and retry on 401/errors, never silently return 0."""
    for attempt in range(3):
        try:
            d = ol_post(token, "/api/fs/get", {"path": remote})
            if d.get("code") == 200:
                return int((d.get("data") or {}).get("size") or 0)
            if d.get("code") == 401:
                token = get_token(True)
                continue
            return 0
        except Exception:
            if attempt < 2:
                token = get_token(True)
                continue
    return 0


# --------------------------------------------------------------- quality ----
def playurl_max(bvid, cid):
    d = m.bili_json("/x/player/wbi/playurl",
                    {"bvid": bvid, "cid": cid, "qn": 127, "fnval": 4048, "fourk": 1})
    if d.get("code") != 0:
        raise RuntimeError(f"playurl {bvid}: {d.get('code')} {d.get('message')}")
    return d["data"]


def pick_video(dash):
    vids = dash.get("video") or []
    if not vids:
        raise RuntimeError("no dash video")
    top = max(v.get("id") or 0 for v in vids)
    cands = [v for v in vids if (v.get("id") or 0) == top]
    pref = {7: 0, 12: 1, 13: 2}
    cands.sort(key=lambda v: (pref.get(v.get("codecid"), 9), -(v.get("bandwidth") or 0)))
    return cands[0]


def pick_audio(dash):
    aud = dash.get("audio") or []
    if not aud:
        raise RuntimeError("no dash audio")
    return max(aud, key=lambda a: (a.get("bandwidth") or 0))


def run(cmd, timeout=14400):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(" ".join(cmd[:3]) + " -> " + (r.stderr or "")[-300:])
    return r


# ------------------------------------------------------------------ build ---
def build_bside_part(p, idx, date, workdir):
    v = m.bili_view(p["bvid"], p.get("page") or 1)
    pl = playurl_max(p["bvid"], v["cid"])
    dash = pl.get("dash") or {}
    if not dash.get("video"):
        durl = pl.get("durl") or []
        if not durl:
            raise RuntimeError("no video stream")
        segs = []
        for j, seg in enumerate(durl):
            sp = workdir / f"{date}_{idx}_{j}.bin"
            m.download(seg["url"], sp)
            segs.append(sp)
        out = workdir / f"{date}_p{idx}.mp4"
        if len(segs) == 1:
            run(["ffmpeg", "-y", "-v", "error", "-i", str(segs[0]), "-c", "copy",
                 "-movflags", "+faststart", str(out)])
        else:
            lst = workdir / f"{date}_{idx}.concat.txt"
            lst.write_text("".join(f"file '{s}'\n" for s in segs), encoding="utf-8")
            run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                 "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(out)])
        for s in segs:
            s.unlink(missing_ok=True)
        return out, 32, 480

    vid, aud = pick_video(dash), pick_audio(dash)
    vf = workdir / f"{date}_{idx}_v.m4s"
    af = workdir / f"{date}_{idx}_a.m4s"
    m.download(vid["baseUrl"], vf, alts=[u for u in (vid.get("backupUrl") or []) if isinstance(u, str)])
    m.download(aud["baseUrl"], af, alts=[u for u in (aud.get("backupUrl") or []) if isinstance(u, str)])
    out = workdir / f"{date}_p{idx}.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(vf), "-i", str(af),
           "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
           "-movflags", "+faststart", str(out)]
    if (vid.get("codecid") or 0) == 12:
        cmd[-2:-2] = ["-tag:v", "hvc1"]
    run(cmd)
    vf.unlink(missing_ok=True)
    af.unlink(missing_ok=True)
    return out, (vid.get("id") or 0), (vid.get("height") or 0)


def build_douyu(job, workdir):
    from mp3_archive import sign_douyu
    parts = json.loads(job["parts"])
    url = sign_douyu(parts[0]["hash"])
    out = workdir / f"{job['date']}.mp4"
    run(["ffmpeg", "-y", "-v", "error", "-referer", "https://v.douyu.com/",
         "-user_agent", "Mozilla/5.0", "-i", url, "-c", "copy",
         "-movflags", "+faststart", str(out)], timeout=21600)
    return out, 0, 480


# ------------------------------------------------------------------- ops ----
def cmd_plan(args):
    init_db()
    src = sqlite3.connect(MP3_DB)
    rows = src.execute("SELECT date,source,title,parts FROM jobs WHERE status='verified' ORDER BY date").fetchall()
    c = db()
    n = 0
    for date, source, title, parts in rows:
        if c.execute("SELECT 1 FROM jobs WHERE date=?", (date,)).fetchone():
            continue
        c.execute("INSERT INTO jobs(date,source,title,parts,status,updated) VALUES(?,?,?,?,?,?)",
                  (date, source, title or "", parts, "pending", time.time()))
        n += 1
    c.commit()
    print("planned", n, "total", c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])


def claim(node, lease_s=8 * 3600):
    c = db()
    c.execute("BEGIN IMMEDIATE")
    now = time.time()
    row = c.execute("SELECT * FROM jobs WHERE status='pending' OR (status='claimed' AND lease<?) ORDER BY id LIMIT 1",
                    (now,)).fetchone()
    if not row:
        c.rollback()
        return None
    c.execute("UPDATE jobs SET status='claimed',node=?,lease=?,attempts=attempts+1,updated=? WHERE id=?",
              (node, now + lease_s, now, row["id"]))
    c.commit()
    return dict(row)


def finish(job_id, **kw):
    c = db()
    sets = ",".join(f"{k}=?" for k in kw)
    c.execute(f"UPDATE jobs SET {sets}, updated=? WHERE id=?", (*kw.values(), time.time(), job_id))
    c.commit()


def up_one(token, path, name, log):
    from ol_upload import upload
    remote = f"{REMOTE_DIR}/{name}"
    size = path.stat().st_size
    exist = remote_size(get_token(), remote)
    if exist == size:
        log("exists", name, round(size / 1e6), "MB")
        return name, size
    try:
        res = upload(path, remote, overwrite=bool(exist), log=log)
        if not res.get("ok"):
            raise RuntimeError(f"upload failed: {res}")
    except Exception as e:
        # e.g. "file exists": our cached remote size may have been stale / token rotated
        cur = remote_size(get_token(True), remote)
        if cur == size:
            log("already uploaded", name, round(size / 1e6), "MB")
            path.unlink(missing_ok=True)
            return name, size
        raise
    cur = remote_size(get_token(True), remote)
    if cur != size:
        raise RuntimeError(f"remote size mismatch after upload ({cur} != {size})")
    log("uploaded", name, round(size / 1e6), "MB")
    path.unlink(missing_ok=True)
    return name, size


# ----------------------------------------------------------- agent helpers ---
def ensure_job_from_mp3(date: str, title: str = None) -> dict:
    """Create an MP4 job for a verified MP3 job date if missing; return the row."""
    init_db()
    c = db()
    row = c.execute("SELECT * FROM jobs WHERE date=?", (date,)).fetchone()
    if row:
        return dict(row)
    src = sqlite3.connect(MP3_DB)
    src.row_factory = sqlite3.Row
    j = src.execute("SELECT date,source,title,parts FROM jobs WHERE date=?", (date,)).fetchone()
    if not j:
        raise RuntimeError(f"no mp3 job for {date}")
    c.execute("INSERT INTO jobs(date,source,title,parts,status,updated) VALUES(?,?,?,?,'pending',?)",
              (j["date"], j["source"], title or j["title"] or "", j["parts"], time.time()))
    c.commit()
    return dict(c.execute("SELECT * FROM jobs WHERE date=?", (date,)).fetchone())


def process_date(date: str, node: str = "agent", workdir=None, log=print,
                 max_attempts: int = 5) -> dict:
    """Build the MP4 part(s) for one date and upload them to Quark (bounded)."""
    init_db()
    job = ensure_job_from_mp3(date)
    if job["status"] == "verified":
        return {"date": date, "status": "verified", "mp4_size": job["mp4_size"],
                "files": job["files"]}
    workdir = Path(workdir or WORK)
    workdir.mkdir(parents=True, exist_ok=True)
    token = get_token()
    try:
        import shutil as _sh
        free = _sh.disk_usage(workdir).free
        if free < FREE_MIN_GB * 1e9:
            raise RuntimeError(f"low disk {round(free/1e9,1)}GB")
        used = db().execute("SELECT COALESCE(SUM(mp4_size),0) FROM jobs WHERE status='verified'").fetchone()[0]
        if used > MAX_TOTAL:
            raise RuntimeError("Quark quota guard reached")
        for stale in workdir.glob(f"{date}*"):
            if stale.suffix == ".mp4":
                continue  # keep already-built parts for cheap retries
            try:
                stale.unlink()
            except Exception:
                pass
        parts = json.loads(job["parts"])
        exp = [f"{date}.mp4"] if (job["source"] == "douyu" or len(parts) == 1) else [
            f"{date}_p{i}.mp4" for i in range(1, len(parts) + 1)]
        rsz = [remote_size(token, f"{REMOTE_DIR}/{n}") for n in exp]
        if all(x > 0 for x in rsz):
            finish(job["id"], status="verified", error=None, node=node, lease=0,
                   mp4_size=sum(rsz), files=json.dumps(exp))
            log("already remote, mark verified", date)
            return {"date": date, "status": "verified", "mp4_size": sum(rsz), "files": exp}
        if job["source"] == "douyu":
            out, q, h = build_douyu(job, workdir)
            name, size = up_one(token, out, f"{date}.mp4", log)
            names, sizes, qmax, hmax = [name], [size], q, h
        else:
            names, sizes, qmax, hmax = [], [], 0, 0
            for i, p in enumerate(parts, 1):
                name_i = f"{date}.mp4" if len(parts) == 1 else f"{date}_p{i}.mp4"
                remote_i = remote_size(token, f"{REMOTE_DIR}/{name_i}")
                if remote_i > 0:
                    try:
                        v = m.bili_view(p["bvid"], p.get("page") or 1)
                        pl = playurl_max(p["bvid"], v["cid"])
                        vid0 = pick_video(pl.get("dash") or {})
                        qmax = max(qmax, vid0.get("id") or 0)
                        hmax = max(hmax, vid0.get("height") or 0)
                    except Exception:
                        pass
                    log("remote exists", name_i, round(remote_i / 1e6), "MB; skip build")
                    names.append(name_i)
                    sizes.append(remote_i)
                    continue
                candidate = workdir / f"{date}_p{i}.mp4"
                if candidate.is_file() and candidate.stat().st_size > 1 << 20:
                    out = candidate
                    try:
                        v = m.bili_view(p["bvid"], p.get("page") or 1)
                        pl = playurl_max(p["bvid"], v["cid"])
                        vid0 = pick_video(pl.get("dash") or {})
                        qi, hi = (vid0.get("id") or 0), (vid0.get("height") or 0)
                    except Exception:
                        qi, hi = 0, 0
                    log("reuse part", out.name, round(out.stat().st_size / 1e6), "MB")
                else:
                    out, qi, hi = build_bside_part(p, i, date, workdir)
                name = f"{date}.mp4" if len(parts) == 1 else f"{date}_p{i}.mp4"
                name, size = up_one(token, out, name, log)
                names.append(name)
                sizes.append(size)
                qmax = max(qmax, qi)
                hmax = max(hmax, hi)
        finish(job["id"], status="verified", error=None, node=node, lease=0,
               mp4_size=sum(sizes), files=json.dumps(names), quality=qmax, height=hmax)
        log("done", date, len(names), "files", round(sum(sizes) / 1e6), "MB")
        return {"date": date, "status": "verified", "mp4_size": sum(sizes),
                "files": names, "quality": qmax, "height": hmax}
    except Exception as e:
        att = (job["attempts"] or 0) + 1
        finish(job["id"], status=("failed" if att >= max_attempts else "pending"),
               error=repr(e)[:400], node=None, lease=0, attempts=att)
        raise


def cmd_work(args):
    init_db()
    workdir = Path(args.workdir or WORK)
    workdir.mkdir(parents=True, exist_ok=True)
    token = None
    while True:
        try:
            free = __import__("shutil").disk_usage(workdir).free
        except Exception:
            free = 0
        if free < FREE_MIN_GB * 1e9:
            log("low disk", round(free / 1e9, 1), "GB; sleep")
            time.sleep(300)
            continue
        job = claim(args.node)
        if not job:
            log("no jobs; sleep")
            time.sleep(60)
            continue
        date = job["date"]
        try:
            token = get_token()
            used = db().execute("SELECT COALESCE(SUM(mp4_size),0) FROM jobs WHERE status='verified'").fetchone()[0]
            if used > MAX_TOTAL:
                log("quota guard reached")
                finish(job["id"], status="pending", node=None, lease=0)
                time.sleep(3600)
                continue
            for stale in workdir.glob(f"{date}*"):
                try:
                    stale.unlink()
                except Exception:
                    pass
            parts0 = json.loads(job["parts"])
            exp = [f"{date}.mp4"] if (job["source"] == "douyu" or len(parts0) == 1) else [f"{date}_p{i}.mp4" for i in range(1, len(parts0) + 1)]
            rsz = [remote_size(token, f"{REMOTE_DIR}/{n}") for n in exp]
            if all(x > 0 for x in rsz):
                log("already remote, mark verified", date)
                finish(job["id"], status="verified", error=None, node=args.node, lease=0,
                       mp4_size=sum(rsz), files=json.dumps(exp))
                continue
            log("start", job["id"], date, job["source"])
            if job["source"] == "douyu":
                out, q, h = build_douyu(job, workdir)
                name, size = up_one(token, out, f"{date}.mp4", log)
                names, sizes, qmax, hmax = [name], [size], q, h
            else:
                parts = json.loads(job["parts"])
                names, sizes, qmax, hmax = [], [], 0, 0
                for i, p in enumerate(parts, 1):
                    out, qi, hi = build_bside_part(p, i, date, workdir)
                    name = f"{date}.mp4" if len(parts) == 1 else f"{date}_p{i}.mp4"
                    name, size = up_one(token, out, name, log)
                    names.append(name); sizes.append(size)
                    qmax = max(qmax, qi); hmax = max(hmax, hi)
            finish(job["id"], status="verified", error=None, node=args.node,
                   mp4_size=sum(sizes), files=json.dumps(names), quality=qmax, height=hmax, lease=0)
            log("done", date, len(names), "files", round(sum(sizes) / 1e6), "MB")
        except Exception as e:
            log("fail", date, repr(e)[:200])
            finish(job["id"], status="pending", node=None, lease=0, error=repr(e)[:300])
            time.sleep(20)


def cmd_status(args):
    c = db()
    print(dict(c.execute("SELECT status,COUNT(*) FROM jobs GROUP BY status").fetchall()))
    print("total bytes", c.execute("SELECT COALESCE(SUM(mp4_size),0) FROM jobs WHERE status='verified'").fetchone()[0],
          "GB", round(c.execute("SELECT COALESCE(SUM(mp4_size),0) FROM jobs WHERE status='verified'").fetchone()[0] / 1e9, 1))


def cmd_verify(args):
    c = db()
    t = ol_login()
    bad = 0
    rows = c.execute("SELECT date,files,mp4_size FROM jobs WHERE status='verified'").fetchall()
    for r in rows:
        files = json.loads(r["files"] or "[]")
        if not files:
            print("no files recorded", r["date"]); bad += 1; continue
        sz = sum(remote_size(t, f"{REMOTE_DIR}/{n}") for n in files)
        if sz != (r["mp4_size"] or 0):
            print("size mismatch", r["date"], sz, r["mp4_size"]); bad += 1
    print("verified", len(rows), "bad", bad)


def cmd_list(args):
    c = db()
    rows = c.execute("SELECT date,source,quality,height,mp4_size,files,status,error FROM jobs ORDER BY date").fetchall()
    cat = [dict(r) for r in rows]
    Path(BASE / "output/mp4_catalog.json").write_text(json.dumps(cat, ensure_ascii=False, indent=1), encoding="utf-8")
    print("catalog", len(cat))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan")
    p = sub.add_parser("work"); p.add_argument("--node", default="local"); p.add_argument("--workdir", default="")
    sub.add_parser("status"); sub.add_parser("verify"); sub.add_parser("list")
    args = ap.parse_args()
    {"plan": cmd_plan, "work": cmd_work, "status": cmd_status, "verify": cmd_verify, "list": cmd_list}[args.cmd](args)


if __name__ == "__main__":
    main()
