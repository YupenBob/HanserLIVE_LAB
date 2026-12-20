#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MP3 archive coordinator + worker for the hanser livestream archive.

Subcommands
-----------
  plan     build data/mp3/jobs.db from official / douyu / verified fan sources
  serve    run the claim API + ingest + uploader pool (coordinator, local)
  work     run on any node: claim -> download -> encode -> embed index -> push
  status   print job counters
  verify   reconcile the Youdao column against the job DB
  catalog  build output/mp3_catalog.json for the web player

Job unit is one stream date.  Official replays split across several videos are
merged into one MP3; Douyu shows are one m3u8 each.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "tools"))
import mp3lib as m  # noqa: E402

DB_PATH = BASE / "data/mp3/jobs.db"
BUF_DIR = Path(os.environ.get("MP3_BUF", "/var/tmp/mp3buf"))
WORK_DIR = Path(os.environ.get("MP3_WORK", "/var/tmp/mp3work"))
MAX_BYTES = 180 * 1024 * 1024          # Youdao mp3 cap is 200MB
BITRATE = 96
QUOTA_LIMIT = 900 * 1024 ** 3
TOKEN = os.environ.get("MP3_TOKEN", "")
LOCK = threading.Lock()


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT UNIQUE, source TEXT, title TEXT, parts TEXT,
        songs TEXT, transcript TEXT, partial INTEGER DEFAULT 0,
        status TEXT DEFAULT 'pending', node TEXT, lease REAL DEFAULT 0,
        attempts INTEGER DEFAULT 0, error TEXT, mp3_size INTEGER,
        segments INTEGER, remote_key TEXT, updated REAL)""")
    conn.commit()


def upd(conn, jid, **kw):
    kw["updated"] = time.time()
    cols = ", ".join(f"{k}=?" for k in kw)
    conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*kw.values(), jid))
    conn.commit()


# --------------------------------------------------------------------- plan ---
def _norm(d):
    try:
        y, mo, dd = map(int, d.split("-"))
        return f"{y:04d}-{mo:02d}-{dd:02d}"
    except Exception:
        return None


def _dt_from_title(t):
    mm = re.search(r"(20\d{2})[.\-年](\d{1,2})[.\-月](\d{1,2})", t or "")
    return f"{mm.group(1)}-{int(mm.group(2)):02d}-{int(mm.group(3)):02d}" if mm else None


def cmd_plan(args):
    rows = {r["date"]: r for r in json.load(open(BASE / "output/archive.json"))["rows"]}
    items = json.load(open(BASE / "tools/.cache/bili_index.json"))["items"]
    conn = db()
    init_db(conn)
    existing = {r["date"] for r in conn.execute("SELECT date FROM jobs")}
    added = 0

    def add(date, source, parts, partial=0):
        nonlocal added
        if not date or date in existing:
            return
        r = rows.get(date) or {}
        conn.execute(
            "INSERT OR IGNORE INTO jobs(date,source,title,parts,songs,transcript,partial,status,updated)"
            " VALUES(?,?,?,?,?,?,?, 'pending', ?)",
            (date, source, r.get("title") or "", json.dumps(parts, ensure_ascii=False),
             json.dumps(r.get("songs") or [], ensure_ascii=False),
             r.get("content") or "", partial, time.time()))
        existing.add(date)
        added += 1

    if not args.only or "official" in args.only:
        byd = {}
        for it in items:
            if it.get("source") != "series":
                continue
            d = _dt_from_title(it["title"])
            if d:
                byd.setdefault(d, []).append((it.get("pubdate") or 0, {"bvid": it["bvid"], "page": 1}))
        for d, parts in sorted(byd.items()):
            add(d, "official", [p for _, p in sorted(parts)])

    if not args.only or "douyu" in args.only:
        for s in json.load(open(BASE / "data/douyu_shows.json")):
            d = _norm(s.get("date_format") or "")
            vl = s.get("video_list") or []
            if not d or not vl:
                continue
            add(d, "douyu", [{"hash": vl[0].get("hash_id"), "title": vl[0].get("title")}],
                partial=1)

    if not args.only or "fan" in args.only:
        for v in json.load(open(BASE / "data/fan_verify.json")):
            if v.get("verdict") != "complete" or not v.get("bvid"):
                continue
            r0 = rows.get(v["date"]) or {}
            u = (r0.get("bili_url") or r0.get("link_pure") or r0.get("link_barrage") or "")
            mm = re.search(r"[?&]p=(\d+)", u or "")
            add(v["date"], "fan", [{"bvid": v["bvid"], "page": int(mm.group(1)) if mm else 1}])
    conn.commit()
    print("jobs added:", added, "total:", conn.execute("SELECT count(*) FROM jobs").fetchone()[0])


# -------------------------------------------------------------------- build ---
def sign_douyu(hash_id: str) -> str:
    r = subprocess.run(["node", str(BASE / "tools/dy_play.js"), hash_id],
                       capture_output=True, text=True, timeout=60)
    d = json.loads(r.stdout)
    if not d.get("ok"):
        raise RuntimeError(f"douyu sign failed: {d.get('err')}")
    return d["data"]["data"]["thumb_video"]["normal"]["url"]


def build_job(job: dict, workdir: Path, server: str = "") -> Path:
    workdir.mkdir(parents=True, exist_ok=True)
    date = job["date"]
    parts = json.loads(job["parts"])
    out = workdir / f"{date}.mp3"
    sources = []
    if job["source"] == "douyu":
        try:
            url = sign_douyu(parts[0]["hash"])
        except Exception:
            url = api(server, "/sign", {"hash": parts[0]["hash"]})["url"]
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-referer", "https://v.douyu.com/",
                            "-user_agent", "Mozilla/5.0", "-i", url, "-vn",
                            "-c:a", "libshine", "-b:a", f"{BITRATE}k", "-ac", "1",
                            "-ar", "44100", str(out)],
                           capture_output=True, text=True, timeout=7200)
        if r.returncode != 0:
            raise RuntimeError(f"douyu ffmpeg: {r.stderr[-300:]}")
        sources = []
    else:
        for p in parts:
            v = m.bili_view(p["bvid"], p.get("page") or 1)
            pl = m.bili_playurl(p["bvid"], v["cid"])
            try:
                a = m.pick_audio(pl)
                src = workdir / f"{p['bvid']}_{v['page']}.m4s"
                m.download(a["baseUrl"], src,
                           alts=[u for u in (a.get("backupUrl") or []) if isinstance(u, str)])
                sources.append(src)
            except RuntimeError:
                # 2017-era videos only expose durl (muxed flv/mp4)
                durl = pl.get("durl") or []
                if not durl:
                    raise
                for i, seg in enumerate(durl):
                    src = workdir / f"{p['bvid']}_{v['page']}_{i}.flv"
                    m.download(seg["url"], src)
                    sources.append(src)
    if sources:
        m.encode_mp3(sources, out, bitrate=BITRATE)
        for s in sources:
            Path(s).unlink(missing_ok=True)
    for br in (64, 48, 32):
        if out.stat().st_size <= MAX_BYTES:
            break
        tmp = out.with_suffix(f".{br}.mp3")
        m.encode_mp3([out], tmp, bitrate=br)
        tmp.replace(out)
    idx = m.build_index(out, date, job["title"], job["source"],
                        json.loads(job["songs"]), job["transcript"])
    idx["partial"] = bool(job["partial"])
    m.embed_index(out, idx)
    return out


# -------------------------------------------------------------------- client ---
def api(server: str, path: str, payload: dict | None = None, method: str | None = None):
    url = server.rstrip("/") + path
    data = None
    headers = {"Content-Type": "application/json"}
    if TOKEN:
        headers["X-Token"] = TOKEN
    if payload is not None:
        data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method=method or ("POST" if data else "GET"))
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


def free_gb(path: Path) -> float:
    return shutil.disk_usage(path).free / 1e9


def cmd_work(args):
    workdir = Path(args.workdir or WORK_DIR)
    sources = [x for x in (args.sources or "").split(",") if x]
    done_count = {"n": 0}
    workdir.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()

    def one(i):
        while not stop.is_set():
            try:
                if free_gb(workdir) < args.buffer_gb * 0.25:
                    time.sleep(30)
                    continue
                if args.limit and done_count["n"] >= args.limit:
                    time.sleep(5)
                    continue
                job = api(args.server, "/claim", {"node": f"{args.node}-{i}",
                                                  "sources": sources,
                                                  "job": args.job})
                if not job or job.get("empty"):
                    time.sleep(10)
                    continue
                jid = job["id"]
                log(f"[{args.node}-{i}] job {jid} {job['date']} {job['source']}")
                hb_stop = threading.Event()

                def _hb():
                    while not hb_stop.wait(300):
                        try:
                            api(args.server, "/heartbeat", {"job": jid})
                        except Exception:
                            pass
                threading.Thread(target=_hb, daemon=True).start()
                try:
                    mp3 = build_job(job, workdir, args.server)
                    size = mp3.stat().st_size
                    url = args.server.rstrip("/") + f"/ingest?job={jid}&name={urllib.parse.quote(mp3.name)}"
                    cmd = ["curl", "-sS", "--max-time", "1800", "-T", str(mp3),
                           "-H", "Content-Type: application/octet-stream"]
                    if TOKEN:
                        cmd += ["-H", f"X-Token: {TOKEN}"]
                    rr = subprocess.run(cmd + [url], capture_output=True, text=True)
                    resp = json.loads(rr.stdout or "{}")
                    if not resp.get("ok"):
                        raise RuntimeError(f"ingest: {resp}")
                    api(args.server, "/pushed", {"job": jid, "size": size})
                    log(f"[{args.node}-{i}] pushed {job['date']} {size/1e6:.0f}MB")
                    mp3.unlink(missing_ok=True)
                    hb_stop.set()
                    done_count["n"] += 1
                    if args.limit and done_count["n"] >= args.limit:
                        log("limit reached, exiting")
                        os._exit(0)
                except Exception as e:
                    hb_stop.set()
                    log(f"[{args.node}-{i}] FAIL {job['date']}: {e}")
                    api(args.server, "/fail", {"job": jid, "error": str(e)[:400]})
                    for f in workdir.glob(f"{job['date']}*"):
                        f.unlink(missing_ok=True)
            except Exception as e:
                log(f"[{args.node}-{i}] loop error: {e}")
                time.sleep(15)

    threads = [threading.Thread(target=one, args=(i,), daemon=True) for i in range(args.workers)]
    for t in threads:
        t.start()
    try:
        while True:
            time.sleep(5)
    except KeyboardInterrupt:
        stop.set()


# -------------------------------------------------------------------- server ---
UPLOAD_Q: queue.Queue = queue.Queue()


def uploader_loop(conn, n=2):
    while True:
        jid, path = UPLOAD_Q.get()
        try:
            if mp3lib_quota_used() > QUOTA_LIMIT:
                log("quota guard hit; requeue in 10min")
                time.sleep(600)
                UPLOAD_Q.put((jid, path))
                continue
            resp = m.upload_file(path, m.column_key(), "audio/mpeg")
            first = (resp.get("data", {}).get("list") or [{}])[0]
            ok = resp.get("code") == 0 and first.get("status") == 0
            if not ok and "存在同名" in str(first.get("msg", "")):
                # idempotent re-upload: confirm the article really exists
                try:
                    names = {i["title"] for i in m.list_column(m.column_key(), 200)}
                    ok = path.name in names
                except Exception:
                    ok = False
            if ok:
                key = first.get("articleKey")
                with LOCK:
                    upd(conn, jid, status="verified", remote_key=key,
                        mp3_size=path.stat().st_size)
                path.unlink(missing_ok=True)
                log(f"uploaded job {jid} -> {key}")
            else:
                raise RuntimeError(str(resp)[:300])
        except Exception as e:
            log(f"upload job {jid} failed: {e}")
            with LOCK:
                row = conn.execute("SELECT attempts FROM jobs WHERE id=?", (jid,)).fetchone()
                attempts = (row["attempts"] if row else 0) + 1
                if attempts >= 3:
                    upd(conn, jid, status="failed", error=str(e)[:400], attempts=attempts)
                    path.unlink(missing_ok=True)
                else:
                    upd(conn, jid, status="uploading", attempts=attempts, error=str(e)[:400])
                    UPLOAD_Q.put((jid, path))
                    time.sleep(30)


def mp3lib_quota_used() -> int:
    try:
        return int(m.quota().get("usedCapacity") or 0)
    except Exception:
        return 0


class Handler(BaseHTTPRequestHandler):
    conn = None

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self):
        return not TOKEN or self.headers.get("X-Token") == TOKEN

    def do_GET(self):
        if self.path.startswith("/status"):
            with LOCK:
                rows = self.conn.execute("SELECT status,count(*) c FROM jobs GROUP BY status").fetchall()
            return self._json({"counts": {r["status"]: r["c"] for r in rows},
                               "buffer_gb": round(free_gb(BUF_DIR), 2)})
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._auth():
            return self._json({"error": "forbidden"}, 403)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/claim":
            now = time.time()
            srcs = body.get("sources") or []
            where = "(status='pending' OR (status='claimed' AND lease<?))"
            args = [now]
            if srcs:
                where += " AND source IN (%s)" % ",".join("?" * len(srcs))
                args += srcs
            if body.get("job"):
                where += " AND id=?"
                args.append(int(body["job"]))
            with LOCK:
                row = self.conn.execute(
                    "SELECT * FROM jobs WHERE " + where +
                    " ORDER BY (source='official') DESC, date LIMIT 1", args).fetchone()
                if not row:
                    return self._json({"empty": True})
                upd(self.conn, row["id"], status="claimed", node=body.get("node"), lease=now + 1800)
            return self._json(dict(row))
        if self.path == "/heartbeat":
            with LOCK:
                upd(self.conn, body["job"], lease=time.time() + 1800)
            return self._json({"ok": True})
        if self.path == "/pushed":
            with LOCK:
                upd(self.conn, body["job"], status="uploading", mp3_size=body.get("size"))
            return self._json({"ok": True})
        if self.path == "/fail":
            with LOCK:
                row = self.conn.execute("SELECT attempts FROM jobs WHERE id=?", (body["job"],)).fetchone()
                attempts = (row["attempts"] if row else 0) + 1
                if attempts >= 3:
                    upd(self.conn, body["job"], status="failed", error=body.get("error"), attempts=attempts)
                else:
                    upd(self.conn, body["job"], status="pending", error=body.get("error"), attempts=attempts)
            return self._json({"ok": True})
        if self.path == "/sign":
            try:
                return self._json({"ok": True, "url": sign_douyu(body["hash"])})
            except Exception as e:
                return self._json({"ok": False, "error": str(e)}, 500)
        self._json({"error": "not found"}, 404)

    def do_PUT(self):
        if not self._auth():
            return self._json({"error": "forbidden"}, 403)
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        jid = int(q.get("job", ["0"])[0])
        name = q.get("name", ["x.mp3"])[0]
        if free_gb(BUF_DIR) < 3:
            return self._json({"ok": False, "error": "buffer low"}, 429)
        BUF_DIR.mkdir(parents=True, exist_ok=True)
        dest = BUF_DIR / name
        n = int(self.headers.get("Content-Length") or 0)
        got = 0
        with open(dest, "wb") as fh:
            while got < n:
                chunk = self.rfile.read(min(1 << 20, n - got))
                if not chunk:
                    break
                fh.write(chunk)
                got += len(chunk)
        if got != n:
            dest.unlink(missing_ok=True)
            return self._json({"ok": False, "error": "short body"}, 400)
        with LOCK:
            upd(self.conn, jid, status="uploading")
        UPLOAD_Q.put((jid, dest))
        return self._json({"ok": True, "bytes": got})


def cmd_serve(args):
    conn = db()
    init_db(conn)
    BUF_DIR.mkdir(parents=True, exist_ok=True)
    # pick up files left in the buffer by a previous coordinator
    for f in sorted(BUF_DIR.glob("*.mp3")):
        date = f.stem
        row = conn.execute("SELECT id FROM jobs WHERE date=?", (date,)).fetchone()
        if row:
            with LOCK:
                upd(conn, row["id"], status="uploading")
            UPLOAD_Q.put((row["id"], f))
            print("requeued", f.name)
    for _ in range(args.uploaders):
        threading.Thread(target=uploader_loop, args=(conn,), daemon=True).start()
    Handler.conn = conn
    srv = ThreadingHTTPServer((args.bind, args.port), Handler)
    print(f"coordinator on http://{args.bind}:{args.port}")
    srv.serve_forever()


# -------------------------------------------------------------------- status ---
def cmd_status(args):
    conn = db()
    init_db(conn)
    for r in conn.execute("SELECT status,count(*) c FROM jobs GROUP BY status"):
        print(f"{r['status']:12s} {r['c']}")
    t = conn.execute("SELECT count(*) c, sum(mp3_size) s FROM jobs WHERE status='verified'").fetchone()
    print(f"verified     {t['c']}  {round((t['s'] or 0)/1e9,2)} GB")


def cmd_verify(args):
    conn = db()
    init_db(conn)
    try:
        items = {i["title"] for i in m.list_column(m.column_key(), 200)}
    except Exception as e:
        print("list failed:", e)
        return
    ok = bad = 0
    for r in conn.execute("SELECT id,date,status FROM jobs WHERE status='verified'"):
        name = f"{r['date']}.mp3"
        if name in items:
            ok += 1
        else:
            bad += 1
            with LOCK:
                upd(conn, r["id"], status="pending", error="missing in column")
    print(f"verified on cloud: {ok}, missing: {bad}")


def _sec(t):
    mm = re.match(r"(\d{1,3}):(\d{2})", t or "")
    return int(mm.group(1)) * 60 + int(mm.group(2)) if mm else 0


def cmd_catalog(args):
    rows = {r["date"]: r for r in json.load(open(BASE / "output/archive.json"))["rows"]}
    conn = db()
    init_db(conn)
    jobs = {r["date"]: dict(r) for r in conn.execute(
        "SELECT date,source,status,mp3_size FROM jobs WHERE status='verified'")}
    urls = {}
    try:
        for it in m.list_column(m.column_key(), 200):
            urls[it["title"]] = it.get("url") or ""
    except Exception as e:
        print("list failed:", e)
    cat = []
    for date, j in sorted(jobs.items()):
        r = rows.get(date) or {}
        name = f"{date}.mp3"
        cat.append({
            "date": date, "title": r.get("title") or "", "source": j["source"],
            "duration_min": r.get("duration_min"), "size": j.get("mp3_size"),
            "url": urls.get(name, ""),
            "songs": [{"t": _sec(s.get("time")), "name": s.get("name") or "",
                       "author": s.get("author") or ""} for s in r.get("songs") or []],
            "cues": [{"t": int(a) * 3600 + int(b) * 60, "text": txt.strip()[:120]}
                     for a, b, txt in __import__("re").findall(
                         r"(?m)^\s*(\d{1,3})\.(\d{2})\s*[；;]\s*(.+)$", r.get("content") or "")],
        })
    out = BASE / "output/mp3_catalog.json"
    json.dump(cat, open(out, "w"), ensure_ascii=False, indent=1)
    print("catalog", len(cat), "with url", sum(1 for c in cat if c["url"]), "->", out)


# ----------------------------------------------------------- agent helpers ---
def ensure_job(date: str, title: str, source: str, parts: list, songs=None,
               transcript: str = "", partial: int = 0) -> dict:
    """Insert a pending MP3 job for a date if none exists; return the row."""
    conn = db()
    init_db(conn)
    row = conn.execute("SELECT * FROM jobs WHERE date=?", (date,)).fetchone()
    if row:
        return dict(row)
    conn.execute(
        "INSERT INTO jobs(date,source,title,parts,songs,transcript,partial,status,updated)"
        " VALUES(?,?,?,?,?,?,?,'pending',?)",
        (date, source or "official", title or "", json.dumps(parts, ensure_ascii=False),
         json.dumps(songs or [], ensure_ascii=False), transcript or "", int(partial), time.time()))
    conn.commit()
    return dict(conn.execute("SELECT * FROM jobs WHERE date=?", (date,)).fetchone())


def _youdao_index() -> dict:
    try:
        return {str(i.get("title")): i for i in m.list_column(m.column_key(), 200)}
    except Exception:
        return {}


def process_date(date: str, workdir=None, log=print, max_attempts: int = 5) -> dict:
    """Build <date>.mp3 and upload it to the Youdao ASR column.

    Bounded and idempotent: skips an already-verified job, links an existing
    Youdao article with the same title, reuses a previously built local file.
    """
    conn = db()
    init_db(conn)
    row = conn.execute("SELECT * FROM jobs WHERE date=?", (date,)).fetchone()
    if not row:
        raise ValueError(f"no mp3 job for {date}")
    if row["status"] == "verified":
        return {"date": date, "status": "verified", "mp3_size": row["mp3_size"],
                "remote_key": row["remote_key"]}
    workdir = Path(workdir or WORK_DIR)
    workdir.mkdir(parents=True, exist_ok=True)
    out = workdir / f"{date}.mp3"
    try:
        col = m.column_key()
        hit = _youdao_index().get(f"{date}.mp3")
        if hit:
            upd(conn, row["id"], status="verified",
                remote_key=hit.get("key") or row["remote_key"],
                mp3_size=hit.get("size") or row["mp3_size"], error=None)
            log(f"{date}: already on Youdao; linked")
            return {"date": date, "status": "verified", "mp3_size": hit.get("size"),
                    "remote_key": hit.get("key")}
        job = dict(row)
        # use the latest archive metadata for the embedded ID3 index
        try:
            arc_rows = {r["date"]: r for r in json.load(open(BASE / "output/archive.json"))["rows"]}
            ar = arc_rows.get(date)
            if ar:
                job["title"] = ar.get("title") or job.get("title") or ""
                job["songs"] = json.dumps(ar.get("songs") or [], ensure_ascii=False)
                job["transcript"] = ar.get("content") or ""
        except Exception:
            pass
        if not (out.is_file() and out.stat().st_size > 1 << 20):
            upd(conn, row["id"], status="building", node="agent", error=None)
            build_job(job, workdir)
        if mp3lib_quota_used() > QUOTA_LIMIT:
            raise RuntimeError("Youdao quota guard hit")
        upd(conn, row["id"], status="uploading", node="agent")
        resp = m.upload_file(out, col, "audio/mpeg")
        first = ((resp.get("data") or {}).get("list") or [{}])[0]
        ok = resp.get("code") == 0 and first.get("status") == 0
        if not ok and "存在同名" in str(first.get("msg", "")):
            ok = f"{date}.mp3" in _youdao_index()
        if not ok:
            raise RuntimeError(f"Youdao upload failed: {str(resp)[:300]}")
        key = first.get("articleKey") or (_youdao_index().get(f"{date}.mp3") or {}).get("key")
        size = out.stat().st_size
        upd(conn, row["id"], status="verified", remote_key=key, mp3_size=size, error=None)
        out.unlink(missing_ok=True)
        log(f"{date}: uploaded {round(size/1e6,1)}MB -> {key}")
        return {"date": date, "status": "verified", "mp3_size": size, "remote_key": key}
    except Exception as e:
        att = (row["attempts"] or 0) + 1
        try:
            upd(conn, row["id"], status=("failed" if att >= max_attempts else "pending"),
                attempts=att, error=str(e)[:400], node="agent")
        except Exception:
            pass
        raise


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--only", nargs="*", choices=["official", "douyu", "fan"])
    p.set_defaults(func=cmd_plan)
    p = sub.add_parser("serve")
    p.add_argument("--bind", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--uploaders", type=int, default=2)
    p.set_defaults(func=cmd_serve)
    p = sub.add_parser("work")
    p.add_argument("--server", required=True)
    p.add_argument("--node", required=True)
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--buffer-gb", type=float, default=10)
    p.add_argument("--workdir", default="")
    p.add_argument("--sources", default="")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--job", type=int, default=0)
    p.set_defaults(func=cmd_work)
    sub.add_parser("status").set_defaults(func=cmd_status)
    sub.add_parser("verify").set_defaults(func=cmd_verify)
    sub.add_parser("catalog").set_defaults(func=cmd_catalog)
    a = ap.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
