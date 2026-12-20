#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Monthly incremental update for the hanser livestream archive.

What it does
------------
1. Asks the site API (https://2550505.com/song) which months/days have records,
   for the last N months (default 3) plus every month after the newest archived date.
2. For dates not yet in output/archive.json it fetches:
      /lives/getinfo        -> title, start, end
      /lives/getbydate      -> song list
      /livecontents/getbydate -> transcript text
   and builds a row using exactly the same schema as build_archive.py.
3. Fills the replay URL from the local Bilibili catalogue (tools/.cache/bili_index.json)
   without touching the network.  Anything scoring below the confidence gate is left
   as "none" so a later human/online pass can fill it.
4. Re-sorts rows, recomputes prevDate/nextDate, refreshes data/dates.json,
   copies archive.json to data/ and rebuilds every deliverable via build_outputs.py.
5. Optionally commits the result (--commit).

Usage
-----
    python3 tools/monthly_update.py                 # dry inspection, no writes
    python3 tools/monthly_update.py --apply         # write archive + rebuild
    python3 tools/monthly_update.py --apply --commit # + git commit
    python3 tools/monthly_update.py --apply --commit --months 6

Exit code: 0 = ok (even if nothing new), 1 = fatal error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(BASE, "tools")
ARCHIVE = os.path.join(BASE, "output", "archive.json")
DATA = os.path.join(BASE, "data")
API = "https://2550505.com/song"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")

sys.path.insert(0, TOOLS)


def log(*a):
    print(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


def api(path, params, tries=4, timeout=25):
    url = API + path + "?" + urllib.parse.urlencode(params)
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "application/json, text/plain, */*",
                "Referer": "https://song.2550505.com/",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:  # noqa: BLE001 - best effort network
            last = e
            import time
            time.sleep(1.5 * (i + 1))
    log("  ! API failed", path, params, repr(last))
    return {"code": -1, "list": []}


def clean(v):
    if v is None:
        return ""
    return str(v).replace("\r\n", "\n").replace("\r", "\n").strip()


def norm_link(v):
    v = clean(v)
    if not v or v in ("暂无", "无", "null", "None", "-", "1"):
        return ""
    if v.startswith("http"):
        return v
    m = BV_RE.search(v)
    return "https://www.bilibili.com/video/" + m.group(0) if m else ""


def parse_dt(s):
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except Exception:  # noqa: BLE001
            pass
    return None


def month_keys(months_back: int, last_date: str) -> list[str]:
    today = date.today().replace(day=1)
    keys = []
    for i in range(months_back + 1):
        y, m = today.year, today.month - i
        while m <= 0:
            m += 12
            y -= 1
        keys.append("%04d-%02d" % (y, m))
    # any month newer than the archive's last date
    if last_date:
        y, m = int(last_date[:4]), int(last_date[5:7])
        cur = today
        while (y, m) <= (cur.year, cur.month):
            k = "%04d-%02d" % (y, m)
            if k not in keys:
                keys.append(k)
            m += 1
            if m == 13:
                y, m = y + 1, 1
    return sorted(set(keys))


def build_row(d: str, info: dict, songs: list, content: str) -> dict:
    start = clean(info.get("start_time"))
    end = clean(info.get("end_time"))
    if end and (end.startswith("0000") or (start and end < start)):
        end = ""
    duration_min = None
    sdt, edt = parse_dt(start), parse_dt(end)
    if sdt and edt:
        dur = (edt - sdt).total_seconds() / 60.0
        if dur > 0:
            duration_min = round(dur)
    content = clean(content)
    missing = content == "" or content in ("暂无", "无", "/", "-", "——")
    has_tr = (not missing) and len(content) > 30
    song_rows = [{"time": s.get("time", ""), "name": clean(s.get("name")),
                  "author": clean(s.get("author"))} for s in songs]
    row = {
        "date": d,
        "weekday": WEEKDAYS[date.fromisoformat(d).weekday()],
        "title": clean(info.get("title")),
        "start": start,
        "end": end,
        "duration_min": duration_min,
        "brief": "",
        "content": content,
        "has_transcript": has_tr,
        "transcript_chars": len(content) if has_tr else 0,
        "link_pure": "",
        "link_barrage": "",
        "info_link": norm_link(info.get("link")),
        "songs": song_rows,
        "song_count": len(song_rows),
        "prevDate": "",
        "nextDate": "",
        "has_link": False,
        "bili_status": "none",
    }
    if not info:
        row["stream_status"] = "no_stream"
    return row


def offline_match(date_str: str, hint: str, index: list, min_score: int = 70):
    """Score catalogue items locally; return best match dict or None."""
    try:
        import bili_search as bs
    except Exception as e:  # noqa: BLE001
        log("  ! bili_search import failed:", e)
        return None
    best = None
    for c in index:
        try:
            if not bs._has_hanser_evidence(c):
                continue
            score, why = bs.score_candidate(c, date_str, hint)
        except Exception:  # noqa: BLE001
            continue
        if score <= 0:
            continue
        if not any(w.startswith(("title-date", "title-monthday", "pub_delta")) for w in why):
            continue
        if best is None or score > best[0]:
            best = (score, c, why)
    if not best or best[0] < min_score:
        return None
    score, c, why = best
    return {
        "bvid": c.get("bvid"),
        "url": c.get("url"),
        "title": c.get("title"),
        "author": c.get("author"),
        "mid": c.get("mid"),
        "pubdate": c.get("pubdate"),
        "duration": c.get("duration"),
        "score": score,
        "reasons": why,
        "source": "catalogue",
        "confidence": "high" if score >= 90 else "medium",
    }


def recompute_neighbors(rows: list[dict]):
    rows.sort(key=lambda r: r["date"])
    for i, r in enumerate(rows):
        r["prevDate"] = rows[i - 1]["date"] if i > 0 else ""
        r["nextDate"] = rows[i + 1]["date"] if i + 1 < len(rows) else ""
        r["has_link"] = bool(r.get("link_pure") or r.get("link_barrage")
                             or r.get("bili_url") or r.get("info_link"))
        if r.get("bili_url"):
            r["bili_status"] = r.get("bili_status") or "matched"
    return rows


def update_dates_json(rows: list[dict], probed: list[str]):
    path = os.path.join(DATA, "dates.json")
    old = {}
    if os.path.exists(path):
        try:
            old = json.load(open(path, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            old = {}
    days = {}
    for r in rows:
        k, dd = r["date"][:7], r["date"][8:10]
        days.setdefault(k, []).append(dd)
    for k in list(days):
        days[k] = sorted(set(days[k]), reverse=True)
    out = {
        "days": days,
        "month_probed": sorted(set(old.get("month_probed") or []) | set(probed)),
        "all_dates": [r["date"] for r in rows],
    }
    if out != old:
        os.makedirs(DATA, exist_ok=True)
        json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return out


GIT_PATHS = ["output", "data/dates.json"]


def git_commit(message: str, paths=None, push: bool = False) -> bool:
    paths = paths or GIT_PATHS
    try:
        existing = [p for p in paths if os.path.exists(os.path.join(BASE, p))]
        if not existing:
            log("git: no paths to stage")
            return False
        subprocess.run(["git", "add", "-A", "--", *existing], cwd=BASE, check=True)
        diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=BASE)
        if diff.returncode == 0:
            log("git: nothing to commit")
            return False
        subprocess.run(["git", "commit", "-q", "-m", message], cwd=BASE, check=True,
                       env={**os.environ,
                            "GIT_AUTHOR_NAME": "hanser-live-bot",
                            "GIT_AUTHOR_EMAIL": "bot@localhost",
                            "GIT_COMMITTER_NAME": "hanser-live-bot",
                            "GIT_COMMITTER_EMAIL": "bot@localhost"})
        log("git: committed")
    except subprocess.CalledProcessError as e:
        log("git: commit failed", e)
        return False
    if push:
        r = subprocess.run(["git", "push", "origin", "HEAD:main"], cwd=BASE,
                           capture_output=True, text=True)
        if r.returncode == 0:
            log("git: pushed")
            return True
        log("git: push failed", (r.stderr or "")[-300:])
        return False
    return True


def site_day(ds: str):
    """Fetch one day's info / songs / transcript from the fan site."""
    info_l = api("/lives/getinfo", {"date": ds}).get("list") or []
    songs_l = api("/lives/getbydate", {"date": ds}).get("list") or []
    cont_l = api("/livecontents/getbydate", {"date": ds}).get("list") or []
    info = info_l[0] if info_l else {}
    content = cont_l[0].get("content") if cont_l else ""
    return info, songs_l, content or ""


def _copy_site_meta(row: dict, fresh: dict) -> dict:
    """Keep links / Bilibili match fields from the existing row."""
    for k in ("link_pure", "link_barrage", "info_link", "bili_match", "bili_conf",
              "bili_url", "bili_status"):
        if row.get(k):
            fresh[k] = row[k]
    fresh["has_link"] = bool(fresh.get("link_pure") or fresh.get("link_barrage")
                             or fresh.get("bili_url") or fresh.get("info_link"))
    return fresh


def make_stub_row(d: str, title: str = "", url: str = "", duration_min=None) -> dict:
    """Placeholder row from the Bilibili series before the fan site records the stream."""
    title = clean(title)
    name = re.sub(r"^【直播回放】", "", title)
    name = re.sub(r"\s*\d{4}年.*$", "", name).strip() or title or d
    row = build_row(d, {"title": name, "start_time": "", "end_time": "", "link": url},
                    [], "暂无")
    url2 = norm_link(url)
    row["link_pure"] = url2
    row["bili_url"] = url2
    row["bili_status"] = "matched"
    row["has_link"] = bool(url2)
    row["duration_min"] = duration_min
    row["stub"] = True
    return row


_DATA_KEYS = ("title", "start", "end", "duration_min", "content", "has_transcript",
              "transcript_chars", "songs", "song_count", "weekday", "has_link")


def _row_changed(old: dict, new: dict) -> bool:
    if bool(old.get("stub")) != bool(new.get("stub")):
        return True
    return any(old.get(k) != new.get(k) for k in _DATA_KEYS)


def run_update(apply: bool = False, months: int = 3, min_score: int = 70,
               refresh_dates=None, rebuild: bool = True, commit: bool = False,
               push: bool = False, logger=None) -> dict:
    """Incremental site update.

    - adds site dates that are unknown *or only stub rows*
    - optionally refreshes existing rows (``refresh_dates``) to pick up newly
      added transcripts / songs / corrected metadata
    Returns {"new": [...], "refreshed": [...], "changed": bool}.
    """
    lf = logger or log
    refresh_dates = set(refresh_dates or [])
    arc = json.load(open(ARCHIVE, encoding="utf-8"))
    rows = arc["rows"]
    by_date = {r["date"]: r for r in rows}
    known_real = {r["date"] for r in rows if not r.get("stub")}
    last_date = max(by_date) if by_date else ""
    lf("archive rows=%d last=%s" % (len(rows), last_date))

    months_list = month_keys(months, last_date)
    lf("probing months:", ", ".join(months_list))
    site_dates = set()
    for mk in months_list:
        d = api("/lives/getdate", {"date": mk + "-01"})
        for dd in d.get("list") or []:
            site_dates.add("%s-%02d" % (mk, int(dd)))
    new_dates = sorted(d for d in site_dates if d not in known_real)
    to_refresh = sorted(d for d in refresh_dates if d in by_date and d not in new_dates)
    lf("new dates:", ", ".join(new_dates) or "-", "| refresh:", ", ".join(to_refresh) or "-")

    index = []
    idx_path = os.path.join(TOOLS, ".cache", "bili_index.json")
    if os.path.exists(idx_path):
        try:
            index = json.load(open(idx_path, encoding="utf-8")).get("items", [])
        except Exception as e:  # noqa: BLE001
            lf("! index load failed:", e)

    new_rows = {}
    refreshed = []
    for ds in new_dates:
        info, songs, content = site_day(ds)
        fresh = build_row(ds, info, songs, content)
        old = by_date.get(ds)
        if old is not None:  # replace a stub row with the real site row
            fresh = _copy_site_meta(old, fresh)
        if not (fresh.get("link_pure") or fresh.get("link_barrage")) and not fresh.get("bili_url"):
            m = offline_match(ds, fresh.get("title", ""), index, min_score)
            if m:
                fresh["bili_match"] = m
                fresh["bili_conf"] = m["confidence"]
                fresh["bili_url"] = m["url"] or ""
                fresh["bili_status"] = "matched"
                fresh["has_link"] = True
        new_rows[ds] = fresh
        lf("  + %s | %s | songs=%d | tr=%d | %s" % (
            ds, fresh["title"][:28], fresh["song_count"], fresh["transcript_chars"],
            "replay:" + (fresh.get("bili_url") or "-")))

    for ds in to_refresh:
        old = by_date[ds]
        info, songs, content = site_day(ds)
        fresh = _copy_site_meta(old, build_row(ds, info, songs, content))
        if _row_changed(old, fresh):
            new_rows[ds] = fresh
            refreshed.append(ds)

    changed = bool(new_rows)
    if changed and apply:
        for ds, row in new_rows.items():
            if ds in by_date:
                rows[rows.index(by_date[ds])] = row
            else:
                rows.append(row)
        recompute_neighbors(rows)
        arc["rows"] = rows
        arc["stream_count"] = len(rows)
        arc["generated_at"] = datetime.now().isoformat(timespec="seconds")
        json.dump(arc, open(ARCHIVE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        update_dates_json(rows, months_list)
        os.makedirs(DATA, exist_ok=True)
        subprocess.run(["cp", ARCHIVE, os.path.join(DATA, "archive.json")], check=True)
        if rebuild:
            py = sys.executable or "python3"
            r = subprocess.run([py, os.path.join(BASE, "build_outputs.py")], cwd=BASE)
            if r.returncode != 0:
                lf("! build_outputs failed with", r.returncode)
                raise RuntimeError("build_outputs failed")
        if commit:
            msg = "auto: 月度更新 %s（新增 %d 场，刷新 %d 场）" % (
                datetime.now().strftime("%Y-%m"), len(new_rows) - len(refreshed), len(refreshed))
            git_commit(msg, push=push)
    return {"new": sorted(set(new_rows) - set(refreshed)), "refreshed": refreshed,
            "changed": changed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Incremental update of the hanser livestream archive")
    ap.add_argument("--months", type=int, default=3, help="look back N months (default 3)")
    ap.add_argument("--apply", action="store_true", help="write archive + rebuild deliverables")
    ap.add_argument("--commit", action="store_true", help="git commit when something changed")
    ap.add_argument("--push", action="store_true", help="git push after commit")
    ap.add_argument("--min-score", type=int, default=70, help="catalogue match confidence gate")
    ap.add_argument("--refresh-days", type=int, default=0,
                    help="also refresh existing rows within the last N days")
    args = ap.parse_args(argv)

    refresh = []
    if args.refresh_days > 0:
        rows = json.load(open(ARCHIVE, encoding="utf-8"))["rows"]
        cutoff = (datetime.now() - timedelta(days=args.refresh_days)).strftime("%Y-%m-%d")
        refresh = [r["date"] for r in rows if r["date"] >= cutoff and not r.get("stub")]
    res = run_update(apply=args.apply, months=args.months, min_score=args.min_score,
                     refresh_dates=refresh, commit=args.commit, push=args.push)
    if not args.apply:
        log("dry run: %d new, %d refreshed would change (use --apply)" % (
            len(res["new"]), len(res["refreshed"])))
    elif not res["changed"]:
        log("no changes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
