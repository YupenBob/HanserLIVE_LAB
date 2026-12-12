#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Scout: near-real-time watcher that triggers the archive update the moment a
new stream shows up.

What it watches
---------------
1. The fan site API (`/song/lives/getdate?date=YYYY-MM-01`): a new day appearing
   in the current month's list means the stream record exists -> trigger update.
2. The official Bilibili replay series (mid 11073, series 407852): a new bvid at
   the top of page 1 means a replay was just uploaded -> log it; trigger the
   site update too (the site usually records the same stream around that time).

Trigger
-------
Runs `tools/monthly_update.py --apply --commit` under a flock, so concurrent
runs are impossible.  If the site has not recorded the stream yet, the update
is a no-op and the scout keeps polling.

State / observability
---------------------
- `logs/scout_state.json` : heartbeat (last check, counters, last trigger)
- `logs/scout.log`        : append-only log
- `/tmp/hanser_scout.lock` : single-instance lock
- `/tmp/hanser_update.lock`: shared with cron so the two never overlap

Usage
-----
    python3 tools/scout.py --once          # single probe, useful for testing
    python3 tools/scout.py                 # run forever (default 15s interval)
    python3 tools/scout.py --interval 10 --bili-interval 60
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import random
import signal
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGS = os.path.join(BASE, "logs")
STATE = os.path.join(LOGS, "scout_state.json")
LOCK = "/tmp/hanser_scout.lock"
UPDATE_LOCK = "/tmp/hanser_update.lock"
API = "https://2550505.com/song"
BILI_SERIES = "https://api.bilibili.com/x/series/archives"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
ARCHIVE = os.path.join(BASE, "output", "archive.json")
BILI_COOKIE_FILE = os.path.join(BASE, "tools", ".bili_cookies.json")


def _bili_cookie() -> str:
    try:
        with open(BILI_COOKIE_FILE, encoding="utf-8") as fh:
            cookies = (json.load(fh) or {}).get("cookies") or {}
        return "; ".join("%s=%s" % (k, v) for k, v in cookies.items())
    except Exception:  # noqa: BLE001
        return ""


def log(msg: str):
    line = "%s %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        os.makedirs(LOGS, exist_ok=True)
        with open(os.path.join(LOGS, "scout.log"), "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


def http_json(url: str, timeout: int = 15):
    headers = {
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://song.2550505.com/",
    }
    if "bilibili.com" in url:
        cookie = _bili_cookie()
        if cookie:
            headers["Cookie"] = cookie
        headers["Referer"] = "https://www.bilibili.com/"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def recent_months() -> list[str]:
    """Current month plus the previous one (late records can land after midnight)."""
    t = date.today()
    out = [t.strftime("%Y-%m")]
    first = t.replace(day=1)
    prev = first - __import__("datetime").timedelta(days=1)
    out.append(prev.strftime("%Y-%m"))
    return out


def site_days(month: str) -> list[str]:
    """Return ['YYYY-MM-DD', ...] recorded in the given month."""
    d = http_json(API + "/lives/getdate?" + urllib.parse.urlencode({"date": month + "-01"}))
    if d.get("code") != 0:
        raise RuntimeError("site getdate code=%s" % d.get("code"))
    return ["%s-%02d" % (month, int(x)) for x in d.get("list") or []]


def series_head(n: int = 12) -> list[str]:
    q = urllib.parse.urlencode({
        "mid": 11073, "series_id": 407852, "only_normal": "true",
        "sort": "desc", "pn": 1, "ps": n,
    })
    d = http_json(BILI_SERIES + "?" + q, timeout=20)
    if d.get("code") != 0:
        raise RuntimeError("bili series code=%s" % d.get("code"))
    return [a.get("bvid") for a in (d.get("data") or {}).get("archives") or [] if a.get("bvid")]


def archive_last_date() -> str:
    try:
        with open(ARCHIVE, encoding="utf-8") as fh:
            rows = json.load(fh).get("rows") or []
        return rows[-1]["date"] if rows else ""
    except Exception:  # noqa: BLE001
        return ""


def load_state() -> dict:
    try:
        with open(STATE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return {"seen_dates": [], "seen_bvids": [], "triggers": 0}


def save_state(st: dict):
    os.makedirs(LOGS, exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def run_update(reason: str) -> bool:
    """Trigger monthly_update.py under the shared update lock."""
    lock_fh = open(UPDATE_LOCK, "w")
    try:
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("[trigger] update already running, skip (%s)" % reason)
            return False
        log("[trigger] %s -> monthly_update.py --apply --commit" % reason)
        r = subprocess.run(
            [sys.executable or "python3", os.path.join(BASE, "tools", "monthly_update.py"),
             "--apply", "--commit"],
            cwd=BASE, capture_output=True, text=True, timeout=900,
        )
        tail = (r.stdout or "").strip().splitlines()[-4:]
        for line in tail:
            log("[update] " + line)
        if r.returncode != 0:
            log("[update] FAILED rc=%s stderr=%s" % (r.returncode, (r.stderr or "")[-300:]))
            return False
        return True
    except Exception as e:  # noqa: BLE001
        log("[update] ERROR %r" % e)
        return False
    finally:
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_UN)
        finally:
            lock_fh.close()


def probe(st: dict, do_update: bool = True) -> bool:
    """One round. Returns True if a trigger happened."""
    last = archive_last_date()
    seen_dates = set(st.get("seen_dates") or [])
    triggered = False

    # --- 1) fan site -------------------------------------------------------
    try:
        days = sorted({d for m in recent_months() for d in site_days(m)})
        st["site_ok"] = True
        st["site_days"] = days
        fresh = [d for d in days if d not in seen_dates and d > last]
        if fresh:
            log("[site] new date(s): %s (archive last=%s)" % (", ".join(fresh), last))
            if do_update and run_update("site new " + ",".join(fresh)):
                triggered = True
                st["triggers"] = int(st.get("triggers") or 0) + 1
                st["last_trigger"] = datetime.now().isoformat(timespec="seconds")
                st["last_trigger_reason"] = "site:" + ",".join(fresh)
        st["seen_dates"] = sorted(seen_dates | set(days))[-400:]
    except Exception as e:  # noqa: BLE001
        st["site_ok"] = False
        st["last_error"] = "site: %r" % e
        log("[site] error %r" % e)

    # --- 2) official Bilibili replay series -------------------------------
    try:
        head = series_head()
        st["bili_ok"] = True
        seen_bvids = set(st.get("seen_bvids") or [])
        fresh_bv = [b for b in head if b not in seen_bvids]
        if fresh_bv:
            log("[bili] new replay(s): %s" % ", ".join(fresh_bv))
            # a new official replay almost always means the site will record it
            # within minutes; trigger a light update attempt as well
            if do_update and not triggered and run_update("bili new " + ",".join(fresh_bv)):
                triggered = True
                st["triggers"] = int(st.get("triggers") or 0) + 1
                st["last_trigger"] = datetime.now().isoformat(timespec="seconds")
                st["last_trigger_reason"] = "bili:" + ",".join(fresh_bv)
        st["seen_bvids"] = sorted(seen_bvids | set(head))[-800:]
    except Exception as e:  # noqa: BLE001
        st["bili_ok"] = False
        st["last_error"] = "bili: %r" % e
        log("[bili] error %r" % e)

    st["last_check"] = datetime.now().isoformat(timespec="seconds")
    st["checks"] = int(st.get("checks") or 0) + 1
    st["pid"] = os.getpid()
    save_state(st)
    return triggered


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Near-real-time watcher for new hanser streams")
    ap.add_argument("--interval", type=float, default=15.0, help="site poll interval seconds (default 15)")
    ap.add_argument("--bili-interval", type=float, default=90.0, help="Bilibili series poll interval seconds (default 90)")
    ap.add_argument("--once", action="store_true", help="single probe then exit")
    ap.add_argument("--no-update", action="store_true", help="only log, never trigger the update")
    args = ap.parse_args(argv)

    lock_fh = open(LOCK, "w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("another scout is already running (lock %s); exit" % LOCK)
        return 0

    st = load_state()
    # first run: seed "seen" so we do not fire on history
    if not st.get("seen_dates"):
        try:
            st["seen_dates"] = sorted({d for m in recent_months() for d in site_days(m)})
        except Exception:  # noqa: BLE001
            st["seen_dates"] = []
        try:
            st["seen_bvids"] = series_head(30)
        except Exception:  # noqa: BLE001
            st["seen_bvids"] = []
        save_state(st)
        log("seeded: %d dates, %d bvids" % (len(st["seen_dates"]), len(st["seen_bvids"])))

    if args.once:
        probe(st, do_update=not args.no_update)
        return 0

    log("scout started pid=%d interval=%.1fs bili=%.1fs" % (os.getpid(), args.interval, args.bili_interval))
    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.__setitem__("flag", True))
    signal.signal(signal.SIGINT, lambda *_: stop.__setitem__("flag", True))

    next_bili = 0.0
    while not stop["flag"]:
        now = time.time()
        if now >= next_bili:
            probe(st, do_update=not args.no_update)
            next_bili = now + args.bili_interval
        else:
            # site-only quick check
            try:
                days = sorted({d for m in recent_months() for d in site_days(m)})
                st["site_ok"] = True
                st["site_days"] = days
                last = archive_last_date()
                seen = set(st.get("seen_dates") or [])
                fresh = [d for d in days if d not in seen and d > last]
                if fresh:
                    log("[site] new date(s): %s" % ",".join(fresh))
                    if not args.no_update and run_update("site new " + ",".join(fresh)):
                        st["triggers"] = int(st.get("triggers") or 0) + 1
                        st["last_trigger"] = datetime.now().isoformat(timespec="seconds")
                        st["last_trigger_reason"] = "site:" + ",".join(fresh)
                st["seen_dates"] = sorted(seen | set(days))[-400:]
                st["last_check"] = datetime.now().isoformat(timespec="seconds")
                st["checks"] = int(st.get("checks") or 0) + 1
                st["pid"] = os.getpid()
                save_state(st)
            except Exception as e:  # noqa: BLE001
                st["site_ok"] = False
                st["last_error"] = "site: %r" % e
                save_state(st)
                log("[site] error %r" % e)
        # polite jitter
        time.sleep(max(1.0, args.interval * (0.8 + random.random() * 0.4)))
    log("scout stopping (signal)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
