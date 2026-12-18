#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the merged (human + Youdao ASR) timestamped transcript database.

- Human cues: archive.json content (H:MM / H.MM; record & summary styles)
- ASR cues: output/asr/<date>.lrc (sentence timestamps)
- Human timestamps are refined against ASR by 3-gram overlap in +-10 min
- Merged timeline: human where human has content, ASR in gaps / human-less dates
Outputs:
  data/transcript_db.sqlite   (segments, human, asr per date)
  data/transcript_db.jsonl.gz (compact export: one doc per date)
  data/transcript_db_stats.json
"""
from __future__ import annotations
import gzip, json, re, sqlite3, sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
ARCH = BASE / "output/archive.json"
ASR_DIR = BASE / "output/asr"
DB = BASE / "data/transcript_db.sqlite"
EXPORT = BASE / "data/transcript_db.jsonl.gz"
STATS = BASE / "data/transcript_db_stats.json"

HPAT = re.compile(r"^\s*(-?\d{1,3})\s*[:：.]\s*(\d{2})\s*(?:[:：]\s*(\d{2}))?\s*[：:；;]?\s*")
LPAT = re.compile(r"^\[(\d+):(\d+)\](.*)$")
META = re.compile(r"^\s*(记录负责|校对|期号|Title|标题|主播|staff)\s*[:：]", re.I)
TAG = re.compile(r"<!--(.*?)-->", re.S)


def norm(s):
    return re.sub(r"[^\w\u4e00-\u9fff]", "", s.lower())


def grams(s, n=3):
    return {s[i:i + n] for i in range(max(0, len(s) - n + 1))}


def clean_text(s):
    s = s.replace("<!--", "").replace("-->", "")
    s = re.sub(r"\s+", " ", s)
    # drop trailing staff/period metadata
    s = re.sub(r"\s*(记录负责|校对|期号|主编|staff)\s*[:：].*$", "", s, flags=re.I)
    s = re.sub(r"^\s*!?--\s*|\s*--\s*$", "", s)
    s = s.strip(" ；;：:!-")
    return s


def parse_human(content):
    cues, cur = [], None
    for line in content.splitlines():
        m = HPAT.match(line)
        if m:
            if cur:
                cues.append(cur)
            h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
            start = max(0, h * 3600 + mi * 60 + s)
            rest = line[m.end():]
            cur = {"start_orig": start, "text": rest,
                   "plain": re.sub(r"<!--.*?-->", "", rest, flags=re.S)}
        elif cur is not None and line.strip():
            cur["text"] += " " + line.strip()
            cur["plain"] += " " + re.sub(r"<!--.*?-->", "", line.strip(), flags=re.S)
    if cur:
        cues.append(cur)
    out = []
    for c in cues:
        text = clean_text(c["text"])
        plain = clean_text(c["plain"])
        if not text:
            continue
        if META.match(text) and len(text) < 60:
            continue
        out.append({"start_orig": c["start_orig"], "text": text,
                    "is_content": 1 if is_content(plain) else 0})
    return out


def parse_asr(path):
    out = []
    for line in open(path, encoding="utf-8", errors="ignore"):
        m = LPAT.match(line.strip())
        if m:
            out.append((int(m.group(1)) * 60 + int(m.group(2)), m.group(3).strip()))
    return out


def is_content(text):
    t = re.sub(r"[^\w\u4e00-\u9fff]", "", text)
    if len(t) < 6:
        return False
    if t.startswith("游戏环节") and "不参与" in t:
        return False
    if t in ("开播", "下播", "游戏开始", "游戏环节开始"):
        return False
    return True


def refine(cue, asr_bins):
    """asr_bins: dict minute -> normalized text. Returns (best_min, score)."""
    g = grams(norm(cue["text"]))
    if not g:
        return cue["start_orig"] // 60, 0.0
    t0 = cue["start_orig"] // 60
    best, bs = t0, 0.0
    for m in range(max(0, t0 - 10), t0 + 11):
        ag = grams(asr_bins.get(m, ""))
        sc = len(g & ag) / len(g)
        if sc > bs:
            best, bs = m, sc
    # keep original unless a clearly better match is found
    return (best, bs) if bs >= 0.02 else (t0, bs)


def main():
    rows = json.load(open(ARCH))["rows"]
    by_date = {r["date"]: r for r in rows}
    import sqlite3 as _sq
    jc = _sq.connect(BASE / "data/mp3/jobs.db")
    for dt, src, title in jc.execute("SELECT date,source,title FROM jobs WHERE status='verified'"):
        if dt not in by_date:
            by_date[dt] = {"date": dt, "title": title or "", "source": src, "transcript_chars": 0,
                           "content": "", "duration_min": None}
    rows = [by_date[d] for d in sorted(by_date) if Path(ASR_DIR / f"{d}.lrc").exists()]
    docs = []
    stats = {"dates": 0, "human_dates": 0, "human_cues": 0, "refined": 0,
             "asr_segments_used": 0, "merged_segments": 0, "human_only": 0, "asr_only": 0}
    conn = sqlite3.connect(DB)
    conn.executescript("""
    DROP TABLE IF EXISTS docs;
    DROP TABLE IF EXISTS segments;
    DROP TABLE IF EXISTS human;
    CREATE TABLE docs(date TEXT PRIMARY KEY, title TEXT, source TEXT, duration_min REAL,
                      has_human INTEGER, style TEXT, human_cues INTEGER, asr_cues INTEGER,
                      human_last_min REAL, asr_last_min REAL);
    CREATE TABLE human(date TEXT, idx INTEGER, start_orig REAL, start_refined REAL,
                       end_refined REAL, text TEXT, is_content INTEGER);
    CREATE TABLE segments(date TEXT, seq INTEGER, start REAL, end REAL, kind TEXT, text TEXT);
    DROP TABLE IF EXISTS asr;
    CREATE TABLE asr(date TEXT, start REAL, end REAL, text TEXT);
    CREATE INDEX idx_seg_date ON segments(date, start);
    CREATE INDEX idx_asr_date ON asr(date, start);
    CREATE INDEX idx_human_date ON human(date, start_refined);
    """)
    for r in rows:
        d = r["date"]
        p = ASR_DIR / f"{d}.lrc"
        if not p.exists():
            continue
        asr = parse_asr(p)
        bins = {}
        for t, txt in asr:
            bins[t // 60] = bins.get(t // 60, "") + norm(txt)
        h_cues = parse_human(r["content"]) if (r.get("transcript_chars") or 0) > 0 else []
        style = "none"
        if h_cues:
            body = r["content"]
            rec = bool(re.search(r"^\s*-?\d{1,3}\.\d{2}\s*[；;]", body, re.M))
            sumy = bool(re.search(r"^\s*\d{1,2}\s*[:：]\s*\d{2}\s", body, re.M))
            style = "record" if rec and not sumy else "summary" if sumy and not rec else "mixed"
        # refine
        hrecs = []
        for i, c in enumerate(h_cues):
            best_min, sc = refine(c, bins)
            hrecs.append({"date": d, "idx": i, "start_orig": c["start_orig"],
                          "start_refined": best_min * 60.0, "text": c["text"],
                          "is_content": c["is_content"], "_score": sc})
        # sort by refined time (keep order stable for ties)
        hrecs.sort(key=lambda x: (x["start_refined"], x["idx"]))
        for i, c in enumerate(hrecs):
            c["idx"] = i
            c["end_refined"] = (hrecs[i + 1]["start_refined"] if i + 1 < len(hrecs)
                                else (asr[-1][0] + 60 if asr else c["start_refined"] + 600))
        # build merged segments
        segs = []
        covered = []
        for c in hrecs:
            if c["is_content"]:
                covered.append((c["start_refined"], c["end_refined"]))
        def in_cov(t):
            return any(a <= t < b for a, b in covered)
        merged = []
        for c in hrecs:
            merged.append((c["start_refined"], c["end_refined"], "human", c["text"]))
            if c["_score"] >= 0.02:
                stats["refined"] += 1
        for t, txt in asr:
            if not in_cov(t):
                end = next((t2 for t2, _ in asr if t2 > t), t + 30)
                merged.append((t, end, "asr", txt))
                stats["asr_segments_used"] += 1
        merged.sort(key=lambda x: (x[0], 0 if x[2] == "asr" else 1))
        # write
        conn.execute("INSERT OR REPLACE INTO docs VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (d, r.get("title") or "", r.get("source") or "", r.get("duration_min"),
                      1 if h_cues else 0, style, len(hrecs), len(asr),
                      round(hrecs[-1]["start_refined"] / 60, 1) if hrecs else 0.0,
                      round(asr[-1][0] / 60, 1) if asr else 0.0))
        for c in hrecs:
            conn.execute("INSERT INTO human VALUES(?,?,?,?,?,?,?)",
                         (d, c["idx"], c["start_orig"], c["start_refined"], c["end_refined"],
                          c["text"], c["is_content"]))
        for seq, (s, e, kind, text) in enumerate(merged):
            conn.execute("INSERT INTO segments VALUES(?,?,?,?,?,?)", (d, seq, s, e, kind, text))
        for ti, (t, txt) in enumerate(asr):
            t2 = asr[ti + 1][0] if ti + 1 < len(asr) else t + 30
            conn.execute("INSERT INTO asr VALUES(?,?,?,?)", (d, t, t2, txt))
        docs.append({"date": d, "title": r.get("title") or "", "source": r.get("source") or "",
                     "has_human": bool(h_cues), "style": style,
                     "segments": [{"start": s, "end": e, "kind": k, "text": t} for s, e, k, t in merged]})
        stats["dates"] += 1
        stats["human_dates"] += 1 if h_cues else 0
        stats["human_cues"] += len(hrecs)
        stats["human_only"] += 1 if h_cues and not asr else 0
        stats["asr_only"] += 1 if asr and not h_cues else 0
        stats["merged_segments"] += len(merged)
        if stats["dates"] % 100 == 0:
            print("done", stats["dates"], flush=True)
    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    with gzip.open(EXPORT, "wt", encoding="utf-8") as fh:
        for d in docs:
            fh.write(json.dumps(d, ensure_ascii=False) + "\n")
    json.dump(stats, open(STATS, "w"), ensure_ascii=False, indent=1)
    print(json.dumps(stats, ensure_ascii=False))
    print("db MB", round(DB.stat().st_size / 1e6, 1), "export MB", round(EXPORT.stat().st_size / 1e6, 1))


if __name__ == "__main__":
    main()
