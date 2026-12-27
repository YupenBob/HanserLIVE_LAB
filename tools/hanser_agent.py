#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hanser live archive agent (systemd service).

Each tick:
  1. discover new Bilibili official replays (series 407852) and (lightly) live-room state
  2. update the 2550505 site (new dates, stub replacement, late human transcripts)
  3. per new date: MP3 -> Youdao (+ Youdao ASR submit/poll/fetch), MP4 -> Quark
  4. rebuild local text deliverables (archive outputs, transcript DB, catalogs)
  5. commit + push to git

Test modes: --once --dry-run | --once --only-date 2026-12-18 [--no-push]
"""
from __future__ import annotations
import argparse
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
TOOLS = BASE / "tools"
sys.path.insert(0, str(TOOLS))
import monthly_update as mu  # noqa: E402
import mp3_archive as m3  # noqa: E402
import mp4_archive as m4  # noqa: E402
import mp3lib as ml  # noqa: E402

STATE_DB = Path(os.environ.get("HANSER_AGENT_DB", BASE / "data/agent/agent.db"))
LOG_DIR = BASE / "logs"
STATE_JSON = LOG_DIR / "agent_state.json"
LOCK_PATH = "/tmp/hanser_agent.lock"
MP3_WORK = Path("/var/tmp/mp3work")
MP4_WORK = Path("/var/tmp/mp4work")
YDC = Path("/home/ubuntu/YoudaoCloud/.venv/bin/python")
YDC_SCRIPT = TOOLS / "ydc_asr.py"
ASR_DIR = BASE / "output/asr"
ARCHIVE = BASE / "output/archive.json"
BILI_MID = 11073
BILI_SERIES = 407852
LIVE_ROOM = 48743
INTERVALS = {"bili": 300, "site": 600, "asr_poll": 300, "live": 120, "index": 86400,
             "refresh": 6 * 3600, "full": 86400, "verify": 86400}
GIT_PATHS = ["output", "data/dates.json", "data/asr/tasks.json",
             "data/transcript_db", "data/transcript_db_stats.json"]


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


def today_cst():
    return (datetime.utcnow() + timedelta(hours=8)).date()


# ------------------------------------------------------------------ state ---
def sdb():
    STATE_DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(STATE_DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE IF NOT EXISTS dates (
      date TEXT PRIMARY KEY, source TEXT, title TEXT, parts TEXT, duration_min INTEGER,
      discovered_at REAL, asr_submitted_at REAL DEFAULT 0, asr_attempts INTEGER DEFAULT 0,
      last_error TEXT, updated REAL);
    CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
    """)
    return c


def kv_get(k, default=None):
    c = sdb()
    r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    c.close()
    return r[0] if r else default


def kv_set(k, v):
    c = sdb()
    c.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
              (k, str(v)))
    c.commit()
    c.close()


def load_archive():
    return json.load(open(ARCHIVE, encoding="utf-8"))


def archive_by_date():
    return {r["date"]: r for r in load_archive()["rows"]}


def mp3_row(ds):
    c = m3.db()
    try:
        r = c.execute("SELECT status,attempts,error FROM jobs WHERE date=?", (ds,)).fetchone()
        return dict(r) if r else None
    finally:
        c.close()


def mp4_row(ds):
    c = m4.db()
    try:
        r = c.execute("SELECT status,attempts,error FROM jobs WHERE date=?", (ds,)).fetchone()
        return dict(r) if r else None
    finally:
        c.close()


def tasks_by_title():
    try:
        d = json.load(open(BASE / "data/asr/tasks.json", encoding="utf-8"))
    except Exception:
        return {}
    out = {}
    for v in d.values():
        t = str(v.get("title", "")).replace(".mp3", "")
        if t:
            out[t] = v
    return out


# -------------------------------------------------------------- discovery ---
def bili_series_sessions(pages=3) -> dict:
    """Return {date: {date,title,videos:[{bvid,pubdate,duration,hour,title}], duration_min}}."""
    groups = {}
    for pn in range(1, pages + 1):
        d = ml.bili_json("/x/series/archives", {
            "mid": BILI_MID, "series_id": BILI_SERIES, "only_normal": "true",
            "sort": "desc", "pn": pn, "ps": 30})
        if d.get("code") != 0:
            raise RuntimeError(f"bili series: {d.get('code')} {d.get('message')}")
        items = (d.get("data") or {}).get("archives") or []
        if not items:
            break
        for it in items:
            title = re.sub(r"<[^>]+>", "", it.get("title") or "")
            mm = re.search(r"(20\d{2})[.\-年](\d{1,2})[.\-月](\d{1,2})", title)
            if not mm:
                continue
            ds = "%s-%02d-%02d" % (mm.group(1), int(mm.group(2)), int(mm.group(3)))
            hm = re.search(r"(\d{1,2})点", title)
            g = groups.setdefault(ds, {"date": ds, "title": title, "videos": []})
            g["videos"].append({"bvid": it.get("bvid"), "pubdate": it.get("pubdate") or 0,
                                "duration": it.get("duration") or 0,
                                "hour": int(hm.group(1)) if hm else 0,
                                "title": title})
        if len(items) < 30:
            break
        time.sleep(0.4)
    for g in groups.values():
        g["videos"].sort(key=lambda v: (v["hour"], v["pubdate"], v["bvid"]))
        g["duration_min"] = round(sum(v.get("duration") or 0 for v in g["videos"]) / 60) or None
    return groups


def expand_session(g: dict) -> dict:
    """Expand videos into (bvid,page) parts using the view API."""
    parts, dur = [], 0
    for v in g["videos"]:
        try:
            first = ml.bili_view(v["bvid"], 1)
        except Exception as e:
            log("  view failed", v["bvid"], repr(e)[:120])
            first = {"pages": 1, "duration": v.get("duration") or 0}
        for p in range(1, max(1, int(first.get("pages") or 1)) + 1):
            if p == 1:
                d = first.get("duration") or 0
            else:
                try:
                    d = ml.bili_view(v["bvid"], p).get("duration") or 0
                except Exception:
                    d = 0
            parts.append({"bvid": v["bvid"], "page": p})
            dur += d
    g["parts"] = parts
    g["duration_min"] = round(dur / 60) if dur else g.get("duration_min")
    return g


def clean_title(t: str) -> str:
    t = re.sub(r"^【直播回放】", "", t or "")
    t = re.sub(r"\s*20\d{2}年.*$", "", t).strip()
    return t or "直播回放"


def ensure_stubs(items, log=log) -> bool:
    """Add placeholder archive rows (source: Bilibili) for dates unknown to the site."""
    arc = load_archive()
    rows = arc["rows"]
    by = {r["date"]: r for r in rows}
    changed = False
    for g in items:
        if g["date"] in by:
            continue
        url = "https://www.bilibili.com/video/" + g["videos"][0]["bvid"]
        rows.append(mu.make_stub_row(g["date"], clean_title(g["title"]), url,
                                     g.get("duration_min")))
        by[g["date"]] = rows[-1]
        changed = True
        log("  + stub", g["date"], clean_title(g["title"]))
    if changed:
        mu.recompute_neighbors(rows)
        arc["rows"] = rows
        arc["stream_count"] = len(rows)
        arc["generated_at"] = datetime.now().isoformat(timespec="seconds")
        json.dump(arc, open(ARCHIVE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        mu.update_dates_json(rows, [])
        subprocess.run(["cp", ARCHIVE, str(BASE / "data/archive.json")], check=True)
        r = subprocess.run([sys.executable or "python3", str(BASE / "build_outputs.py")],
                           cwd=str(BASE))
        if r.returncode != 0:
            raise RuntimeError("build_outputs failed")
    return changed


def ensure_archive_links(items, log=log) -> bool:
    """Fill the Bilibili URL on existing site rows that lack one (discovery backfill)."""
    arc = load_archive()
    rows = arc["rows"]
    by = {r["date"]: r for r in rows}
    changed = False
    for g in items:
        r = by.get(g["date"])
        if not r or r.get("stub") or r.get("bili_url") or r.get("link_pure"):
            continue
        url = "https://www.bilibili.com/video/" + g["videos"][0]["bvid"]
        r["bili_url"] = url
        r["bili_status"] = "matched"
        r["bili_conf"] = "high"
        r["has_link"] = True
        changed = True
        log("  + bili link", g["date"], url)
    if changed:
        mu.recompute_neighbors(rows)
        arc["rows"] = rows
        arc["generated_at"] = datetime.now().isoformat(timespec="seconds")
        json.dump(arc, open(ARCHIVE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        mu.update_dates_json(rows, [])
        subprocess.run(["cp", ARCHIVE, str(BASE / "data/archive.json")], check=True)
        r = subprocess.run([sys.executable or "python3", str(BASE / "build_outputs.py")],
                           cwd=str(BASE))
        if r.returncode != 0:
            raise RuntimeError("build_outputs failed")
    return changed



def live_probe() -> tuple:
    url = "https://api.live.bilibili.com/room/v1/Room/get_info?room_id=%d" % LIVE_ROOM
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                               "Referer": "https://live.bilibili.com/"})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.loads(r.read().decode("utf-8", "replace"))
    data = d.get("data") or {}
    return int(data.get("live_status") or 0), data.get("title") or ""


# ------------------------------------------------------------------ site ----
def refresh_candidates(log):
    if time.time() - float(kv_get("refresh_last", 0) or 0) < INTERVALS["refresh"]:
        return []
    rows = load_archive()["rows"]
    cutoff = (today_cst() - timedelta(days=60)).isoformat()
    cand = [r["date"] for r in rows if r["date"] >= cutoff and not r.get("stub")]
    empties = sorted(r["date"] for r in rows if not r.get("stub") and not r.get("has_transcript"))
    if empties:
        start = int(kv_get("empty_cursor", 0) or 0) % len(empties)
        cand += (empties + empties)[start:start + 12]
        kv_set("empty_cursor", (start + 12) % len(empties))
    kv_set("refresh_last", time.time())
    return sorted(set(cand))


def site_tick(log=log, dry=False) -> dict:
    refresh = [] if dry else refresh_candidates(log)
    res = mu.run_update(apply=not dry, months=3, refresh_dates=refresh, commit=False,
                        logger=log)
    return res


# ------------------------------------------------------------------- ASR ----
def run_ydc(args, timeout=600):
    cmd = [str(YDC), str(YDC_SCRIPT), *args]
    return subprocess.run(cmd, cwd=str(BASE), capture_output=True, text=True, timeout=timeout)


def asr_orchestrate(log=log, dates=None):
    """Submit pending dates, poll and fetch; returns set of dates with newly fetched LRC."""
    dates = [d for d in (dates or []) if d]
    if not dates:
        return set()
    c = sdb()
    states = {r["date"]: r for r in c.execute("SELECT * FROM dates")}
    c.close()
    tasks = tasks_by_title()
    # submit
    for ds in dates:
        st = states.get(ds)
        lrc = ASR_DIR / f"{ds}.lrc"
        mp3 = mp3_row(ds)
        if not st or lrc.exists() or not mp3 or mp3.get("status") != "verified":
            continue
        t = tasks.get(ds)
        if t and t.get("status") in ("submitted", "done", "running"):
            continue
        if (st["asr_attempts"] or 0) >= 3:
            continue
        if time.time() - float(st["asr_submitted_at"] or 0) < 3600:
            continue
        try:
            r = run_ydc(["submit", "--dates", ds, "--sleep", "1"])
            log("  asr submit", ds, (r.stdout or r.stderr or "").strip()[-120:])
        except Exception as e:
            log("  asr submit error", ds, repr(e)[:160])
        c = sdb()
        c.execute("UPDATE dates SET asr_submitted_at=?, asr_attempts=COALESCE(asr_attempts,0)+1,"
                  " updated=? WHERE date=?", (time.time(), time.time(), ds))
        c.commit()
        c.close()
    # poll + fetch (throttled)
    if time.time() - float(kv_get("last_asr_poll", 0) or 0) >= INTERVALS["asr_poll"]:
        try:
            r = run_ydc(["poll"], timeout=300)
            log("  asr poll", (r.stdout or r.stderr or "").strip().splitlines()[-1][:120])
        except Exception as e:
            log("  asr poll error", repr(e)[:160])
        pending = []
        for ds in dates:
            if mp3_row(ds) and mp3_row(ds).get("status") == "verified" and not (ASR_DIR / f"{ds}.lrc").exists():
                pending.append(ds)
        if pending:
            try:
                r = run_ydc(["fetch", "--dates", ",".join(pending), "--sleep", "1"], timeout=900)
                log("  asr fetch", (r.stdout or r.stderr or "").strip()[-200:])
            except Exception as e:
                log("  asr fetch error", repr(e)[:160])
        kv_set("last_asr_poll", time.time())
    new_lrc = set()
    for ds in dates:
        if (ASR_DIR / f"{ds}.lrc").exists():
            new_lrc.add(ds)
    return new_lrc


# --------------------------------------------------------------- pipeline ---
def process_dates(state_rows, log=log, only_date=None, skip_mp3=False, skip_mp4=False,
                  skip_asr=False, dry=False):
    """Advance each state date through MP3 / ASR / MP4. Returns (changed flags set)."""
    out = {"mp3_changed": False, "mp4_changed": False, "errors": []}
    for st in state_rows:
        ds = st["date"]
        if only_date and ds != only_date:
            continue
        # ---- MP3 (also creates the MP3 job row used by MP4) ----
        mrow = mp3_row(ds)
        if mrow is None:
            ar = archive_by_date().get(ds) or {}
            m3.ensure_job(ds, ar.get("title") or st["title"] or "", "official",
                          json.loads(st["parts"] or "[]"),
                          ar.get("songs") or [], ar.get("content") or "", 0)
            mrow = mp3_row(ds)
        if not skip_mp3 and mrow and mrow.get("status") != "verified":
            if not (mrow.get("status") == "failed" and (mrow.get("attempts") or 0) >= 5):
                try:
                    res = m3.process_date(ds, workdir=MP3_WORK, log=log)
                    if res.get("status") == "verified":
                        out["mp3_changed"] = True
                except Exception as e:
                    log("  mp3 error", ds, repr(e)[:200])
                    out["errors"].append((ds, "mp3", str(e)[:200]))
        # ---- ASR submit (fast) ----
        if not skip_asr:
            try:
                asr_orchestrate(log, dates=[ds])
            except Exception as e:
                log("  asr error", ds, repr(e)[:160])
        # ---- MP4 (long) ----
        vrow = mp4_row(ds)
        if vrow is None and mrow:
            try:
                m4.ensure_job_from_mp3(ds)
                vrow = mp4_row(ds)
            except Exception as e:
                log("  mp4 ensure error", ds, repr(e)[:160])
        if not skip_mp4 and vrow and vrow.get("status") != "verified":
            if not (vrow.get("status") == "failed" and (vrow.get("attempts") or 0) >= 5):
                try:
                    res = m4.process_date(ds, node="agent", workdir=MP4_WORK, log=log)
                    if res.get("status") == "verified":
                        out["mp4_changed"] = True
                except Exception as e:
                    log("  mp4 error", ds, repr(e)[:200])
                    out["errors"].append((ds, "mp4", str(e)[:200]))
    return out


def rebuild_transcript_db(dates, log=log):
    dates = sorted(d for d in dates if (ASR_DIR / f"{d}.lrc").exists())
    if not dates:
        return False
    r = subprocess.run([sys.executable or "python3", str(TOOLS / "build_transcript_db.py"),
                        "--dates", ",".join(dates)], cwd=str(BASE), capture_output=True, text=True)
    log("  tdb", r.stdout.strip().splitlines()[-1][:160] if r.stdout.strip() else r.stderr[-160:])
    return r.returncode == 0


def rebuild_catalogs(log=log):
    for args in ((str(TOOLS / "mp3_archive.py"), "catalog"),
                 (str(TOOLS / "mp4_archive.py"), "list")):
        r = subprocess.run([sys.executable or "python3", *args], cwd=str(BASE),
                           capture_output=True, text=True)
        if r.returncode != 0:
            log("  catalog error", args[1], r.stderr[-160:])


def git_dirty() -> bool:
    r = subprocess.run(["git", "status", "--porcelain", "--", *GIT_PATHS], cwd=str(BASE),
                       capture_output=True, text=True)
    return bool(r.stdout.strip())


def git_publish(message, log=log, push=True) -> bool:
    existing = [p for p in GIT_PATHS if (BASE / p).exists()]
    subprocess.run(["git", "add", "-A", "--", *existing], cwd=str(BASE), check=True)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=str(BASE)).returncode == 0:
        return False
    env = {**os.environ, "GIT_AUTHOR_NAME": "hanser-live-bot",
           "GIT_AUTHOR_EMAIL": "bot@localhost", "GIT_COMMITTER_NAME": "hanser-live-bot",
           "GIT_COMMITTER_EMAIL": "bot@localhost"}
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=str(BASE), check=True, env=env)
    log("git: committed", message[:80])
    if not push:
        return True
    r = subprocess.run(["git", "push", "origin", "HEAD:main"], cwd=str(BASE),
                       capture_output=True, text=True)
    if r.returncode != 0:
        log("git push failed, trying fetch+rebase:", (r.stderr or "")[-160:])
        subprocess.run(["git", "fetch", "origin"], cwd=str(BASE))
        rb = subprocess.run(["git", "rebase", "origin/main"], cwd=str(BASE),
                            capture_output=True, text=True)
        if rb.returncode != 0:
            subprocess.run(["git", "rebase", "--abort"], cwd=str(BASE))
            log("git rebase failed; auto-push paused")
            return False
        r = subprocess.run(["git", "push", "origin", "HEAD:main"], cwd=str(BASE),
                           capture_output=True, text=True)
    if r.returncode == 0:
        log("git: pushed")
        return True
    log("git push failed", (r.stderr or "")[-160:])
    return False


# ------------------------------------------------------------------- tick ---
def tick(opts, log=log):
    now = time.time()
    persist = not opts.dry_run
    changed_dates = set()
    actions = []
    live_state, live_title = None, ""
    # live room (light)
    if time.time() - float(kv_get("last_live", 0) or 0) >= INTERVALS["live"]:
        try:
            live_state, live_title = live_probe()
            old = kv_get("live_status", "")
            if persist:
                kv_set("live_status", live_state)
                kv_set("live_title", live_title)
                kv_set("last_live", now)
            if old != "" and str(old) != str(live_state):
                log("live status", old, "->", live_state, live_title)
                if str(old) == "1" and str(live_state) != "1":
                    kv_set("last_bili", 0)  # stream ended: check the replay soon
            actions.append("live:%s" % live_state)
        except Exception as e:
            log("live probe error", repr(e)[:120])
    # Bilibili series discovery
    if now - float(kv_get("last_bili", 0) or 0) >= INTERVALS["bili"]:
        try:
            sessions = bili_series_sessions()
            state_dates = {r["date"] for r in sdb().execute("SELECT date FROM dates")}
            m3c = sqlite3.connect(str(m3.DB_PATH))
            mp3_dates = {r[0] for r in m3c.execute("SELECT date FROM jobs")}
            m3c.close()
            cand = []
            for ds, g in sessions.items():
                if opts.only_date and ds != opts.only_date:
                    continue
                if ds in state_dates or ds in mp3_dates:
                    continue
                cand.append(expand_session(g))
            if cand:
                log("bili new sessions:", ", ".join(g["date"] for g in cand))
                if persist:
                    kv_set("last_bili", now)
                    c = sdb()
                    for g in cand:
                        c.execute("INSERT OR IGNORE INTO dates(date,source,title,parts,duration_min,"
                                  "discovered_at,updated) VALUES(?,?,?,?,?,?,?)",
                                  (g["date"], "official", clean_title(g["title"]),
                                   json.dumps(g.get("parts") or []), g.get("duration_min"),
                                   now, now))
                    c.commit()
                    c.close()
                    a = ensure_stubs(cand, log)
                    b = ensure_archive_links(cand, log)
                    if a or b:
                        actions.append("archive:" + ",".join(g["date"] for g in cand))
                else:
                    actions.append("would_add:" + ",".join(g["date"] for g in cand))
            if persist:
                kv_set("last_bili", now)
        except Exception as e:
            log("bili discovery error", repr(e)[:200])
    # site update
    if now - float(kv_get("last_site", 0) or 0) >= INTERVALS["site"] or opts.once:
        try:
            res = site_tick(log, dry=opts.dry_run)
            changed_dates |= set(res.get("new") or []) | set(res.get("refreshed") or [])
            if res.get("changed"):
                actions.append("site:%d+%d" % (len(res.get("new") or []),
                                                len(res.get("refreshed") or [])))
            if persist:
                kv_set("last_site", now)
        except Exception as e:
            log("site update error", repr(e)[:200])
    # queue
    state_rows = [dict(r) for r in sdb().execute("SELECT * FROM dates ORDER BY date")]
    if not opts.dry_run and state_rows:
        p = process_dates(state_rows, log=log, only_date=opts.only_date,
                          skip_mp3=opts.skip_mp3, skip_mp4=opts.skip_mp4,
                          skip_asr=opts.skip_asr, dry=False)
        if p["mp3_changed"]:
            actions.append("mp3")
        if p["mp4_changed"]:
            actions.append("mp4")
        if p["errors"]:
            actions.append("errors:%d" % len(p["errors"]))
    # transcript DB rebuild trigger
    need_tdb = set()
    full_ran = False
    if not opts.dry_run:
        # nightly full rebuild first, so per-date exports are normalised deterministically
        if now - float(kv_get("last_full", 0) or 0) >= INTERVALS["full"]:
            try:
                r = subprocess.run([sys.executable or "python3",
                                    str(TOOLS / "build_transcript_db.py"), "--full",
                                    "--no-combined"], cwd=str(BASE), capture_output=True,
                                   text=True, timeout=7200)
                log("tdb full:", (r.stdout or r.stderr or "").strip()[-160:])
                full_ran = True
            except Exception as e:
                log("tdb full error", repr(e)[:160])
            kv_set("last_full", now)
        manifest_dates = set()
        try:
            manifest_dates = set(json.load(open(BASE / "data/transcript_db/manifest.json",
                                                encoding="utf-8")).get("dates", {}))
        except Exception:
            pass
        lrc_dates = {p.stem for p in ASR_DIR.glob("*.lrc")}
        need_tdb = {d for d in lrc_dates if d in changed_dates or d not in manifest_dates}
        if full_ran:
            need_tdb = set()
            actions.append("tdb_full")
        elif need_tdb:
            rebuild_transcript_db(need_tdb, log)
            actions.append("tdb:%d" % len(need_tdb))
        # catalogs + publish when something changed
        if changed_dates or actions or any(x.startswith("mp3") or x.startswith("mp4") for x in actions):
            rebuild_catalogs(log)
        publish_needed = bool(changed_dates or need_tdb or full_ran or "mp3" in actions
                              or "mp4" in actions or git_dirty()
                              or any(a.startswith(("stubs:", "archive:")) for a in actions))
        if publish_needed and not opts.no_git:
            dates_s = ",".join(sorted(changed_dates)) or "queue"
            ok = git_publish("auto: %s 更新（%s）" % (dates_s[:80], ",".join(actions) or "queue"),
                             log=log, push=not opts.no_push)
            if ok:
                actions.append("published")
    # daily full rebuild / Bilibili index refresh
    if not opts.dry_run:
        if now - float(kv_get("last_index", 0) or 0) >= INTERVALS["index"]:
            try:
                r = subprocess.run([sys.executable or "python3", str(TOOLS / "bili_search.py"),
                                    "--build-index"], cwd=str(BASE), capture_output=True,
                                   text=True, timeout=3600)
                log("bili index refresh:", (r.stdout or r.stderr or "").strip()[-120:])
            except Exception as e:
                log("bili index error", repr(e)[:160])
            kv_set("last_index", now)
        if now - float(kv_get("last_verify", 0) or 0) >= INTERVALS["verify"]:
            try:
                r = subprocess.run([sys.executable or "python3", str(TOOLS / "mp4_archive.py"),
                                    "verify"], cwd=str(BASE), capture_output=True, text=True,
                                   timeout=3600)
                tail = ((r.stdout or "") + (r.stderr or "")).strip()[-160:]
                log("mp4 verify:", tail)
                if "bad 0" in tail:
                    kv_set("last_verify", now)
            except Exception as e:
                log("mp4 verify error", repr(e)[:160])
    # heartbeat
    if persist:
        try:
            st_rows = [dict(r) for r in sdb().execute("SELECT * FROM dates ORDER BY date")]
            hb = {"time": datetime.now().isoformat(timespec="seconds"),
                  "pid": os.getpid(),
                  "last_bili": kv_get("last_bili"), "last_site": kv_get("last_site"),
                  "last_asr_poll": kv_get("last_asr_poll"),
                  "live": {"status": live_state, "title": live_title},
                  "state_dates": len(st_rows), "actions": actions,
                  "dates": [s["date"] for s in st_rows[-20:]]}
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            json.dump(hb, open(STATE_JSON, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except Exception as e:
            log("heartbeat error", repr(e)[:120])
    log("tick done", ",".join(actions) or "-")
    return actions


def main(argv=None):
    ap = argparse.ArgumentParser(description="Hanser live archive agent")
    ap.add_argument("--once", action="store_true", help="run one tick and exit")
    ap.add_argument("--dry-run", action="store_true", help="discover/print only, no writes")
    ap.add_argument("--only-date", default="", help="limit Bilibili discovery/processing to one date")
    ap.add_argument("--no-git", action="store_true")
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--skip-mp3", action="store_true")
    ap.add_argument("--skip-mp4", action="store_true")
    ap.add_argument("--skip-asr", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--sleep", type=int, default=30, help="seconds between ticks in loop mode")
    opts = ap.parse_args(argv)
    if opts.status:
        c = sdb()
        print("kv:", {r["k"]: r["v"] for r in c.execute("SELECT * FROM kv")})
        for r in c.execute("SELECT date,title,parts,last_error FROM dates ORDER BY date"):
            print("state:", dict(r))
        c.close()
        return 0
    lock_fd = None
    if not opts.dry_run:
        lock_fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("another agent instance is running; exit")
            return 0
    if opts.once or opts.dry_run:
        tick(opts)
        return 0
    while True:
        try:
            tick(opts)
        except Exception as e:  # keep the daemon alive
            log("tick error", repr(e)[:300])
        time.sleep(max(5, opts.sleep))


if __name__ == "__main__":
    sys.exit(main())
