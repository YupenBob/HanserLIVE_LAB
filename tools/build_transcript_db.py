#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the merged (human + Youdao ASR) timestamped transcript database.

- Human cues: archive.json content (H:MM / H.MM; record & summary styles)
- ASR cues: output/asr/<date>.lrc (sentence timestamps)
- Human timestamps are refined against ASR by 3-gram overlap in +-10 min
- Merged timeline: human where human has content, ASR in gaps / human-less dates

Outputs:
  data/transcript_db.sqlite            (local DB: segments / human / asr)
  data/transcript_db/<date>.jsonl.gz   (per-date merged timeline, committed)
  data/transcript_db/manifest.json     (index of exported dates)
  data/transcript_db_stats.json        (aggregate stats)
  data/transcript_db.jsonl.gz          (combined export, only on --full; local convenience)

Usage:
  python3 tools/build_transcript_db.py              # full rebuild
  python3 tools/build_transcript_db.py --full       # explicit full rebuild
  python3 tools/build_transcript_db.py --dates 2026-12-18,2026-12-14   # incremental
"""
from __future__ import annotations
import argparse, gzip, json, re, sqlite3, sys, time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
ARCH = BASE / "output/archive.json"
ASR_DIR = BASE / "output/asr"
DB = BASE / "data/transcript_db.sqlite"
EXPORT = BASE / "data/transcript_db.jsonl.gz"
EXPORT_DIR = BASE / "data/transcript_db"
MANIFEST = EXPORT_DIR / "manifest.json"
STATS = BASE / "data/transcript_db_stats.json"

HPAT = re.compile(r"^\s*(-?\d{1,3})\s*[:：.]\s*(\d{2})\s*(?:[:：]\s*(\d{2}))?\s*[：:；;]?\s*")
LPAT = re.compile(r"^\[(\d+):(\d+)\](.*)$")
META = re.compile(r"^\s*(记录负责|校对|期号|Title|标题|主播|staff)\s*[:：]", re.I)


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
    return (best, bs) if bs >= 0.02 else (t0, bs)


SCHEMA = """
CREATE TABLE IF NOT EXISTS docs(date TEXT PRIMARY KEY, title TEXT, source TEXT, duration_min REAL,
                  has_human INTEGER, style TEXT, human_cues INTEGER, asr_cues INTEGER,
                  human_last_min REAL, asr_last_min REAL);
CREATE TABLE IF NOT EXISTS human(date TEXT, idx INTEGER, start_orig REAL, start_refined REAL,
                   end_refined REAL, text TEXT, is_content INTEGER, score REAL);
CREATE TABLE IF NOT EXISTS segments(date TEXT, seq INTEGER, start REAL, end REAL, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS asr(date TEXT, start REAL, end REAL, text TEXT);
CREATE INDEX IF NOT EXISTS idx_seg_date ON segments(date, start);
CREATE INDEX IF NOT EXISTS idx_asr_date ON asr(date, start);
CREATE INDEX IF NOT EXISTS idx_human_date ON human(date, start_refined);
"""


def open_db(full: bool):
    conn = sqlite3.connect(DB)
    if full:
        conn.executescript("DROP TABLE IF EXISTS docs; DROP TABLE IF EXISTS segments;"
                           "DROP TABLE IF EXISTS human; DROP TABLE IF EXISTS asr;")
    conn.executescript(SCHEMA)
    # migrate old local DBs without human.score
    cols = [r[1] for r in conn.execute("PRAGMA table_info(human)")]
    if "score" not in cols:
        conn.execute("ALTER TABLE human ADD COLUMN score REAL")
    return conn


def build_doc(r, asr):
    """Return (doc, human_rows, asr_rows, merged_rows, refined_count)."""
    d = r["date"]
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
    hrecs, refined = [], 0
    for i, c in enumerate(h_cues):
        best_min, sc = refine(c, bins)
        if sc >= 0.02:
            refined += 1
        hrecs.append({"date": d, "idx": i, "start_orig": c["start_orig"],
                      "start_refined": best_min * 60.0, "text": c["text"],
                      "is_content": c["is_content"], "score": sc})
    hrecs.sort(key=lambda x: (x["start_refined"], x["idx"]))
    for i, c in enumerate(hrecs):
        c["idx"] = i
        c["end_refined"] = (hrecs[i + 1]["start_refined"] if i + 1 < len(hrecs)
                            else (asr[-1][0] + 60 if asr else c["start_refined"] + 600))
    covered = [(c["start_refined"], c["end_refined"]) for c in hrecs if c["is_content"]]
    merged = [(c["start_refined"], c["end_refined"], "human", c["text"]) for c in hrecs]
    for t, txt in asr:
        if not any(a <= t < b for a, b in covered):
            end = next((t2 for t2, _ in asr if t2 > t), t + 30)
            merged.append((t, end, "asr", txt))
    merged.sort(key=lambda x: (x[0], 0 if x[2] == "asr" else 1))
    doc = {"date": d, "title": r.get("title") or "", "source": r.get("source") or "",
           "has_human": bool(h_cues), "style": style,
           "segments": [{"start": s, "end": e, "kind": k, "text": t} for s, e, k, t in merged]}
    docrow = (d, r.get("title") or "", r.get("source") or "", r.get("duration_min"),
              1 if h_cues else 0, style, len(hrecs), len(asr),
              round(hrecs[-1]["start_refined"] / 60, 1) if hrecs else 0.0,
              round(asr[-1][0] / 60, 1) if asr else 0.0)
    asr_rows = [(d, t, (asr[i + 1][0] if i + 1 < len(asr) else t + 30), txt)
                for i, (t, txt) in enumerate(asr)]
    return doc, docrow, hrecs, asr_rows, merged, refined


def load_rows():
    rows = json.load(open(ARCH))["rows"]
    by_date = {r["date"]: r for r in rows}
    jc = sqlite3.connect(BASE / "data/mp3/jobs.db")
    for dt, src, title in jc.execute("SELECT date,source,title FROM jobs WHERE status='verified'"):
        if dt not in by_date:
            by_date[dt] = {"date": dt, "title": title or "", "source": src, "transcript_chars": 0,
                           "content": "", "duration_min": None}
    return {d: by_date[d] for d in sorted(by_date) if Path(ASR_DIR / f"{d}.lrc").exists()}


def write_export(doc):
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    dest = EXPORT_DIR / f"{doc['date']}.jsonl.gz"
    raw = (json.dumps(doc, ensure_ascii=False) + "\n").encode("utf-8")
    # deterministic gzip header (mtime=0) so unchanged dates do not dirty git
    with open(dest, "wb") as f:
        with gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as fh:
            fh.write(raw)
    return dest


def recompute_stats(conn):
    q = lambda sql: conn.execute(sql).fetchone()[0]
    return {
        "dates": q("SELECT count(*) FROM docs"),
        "human_dates": q("SELECT count(*) FROM docs WHERE has_human=1"),
        "human_cues": q("SELECT count(*) FROM human"),
        "refined": q("SELECT count(*) FROM human WHERE score>=0.02"),
        "asr_segments_used": q("SELECT count(*) FROM segments WHERE kind='asr'"),
        "merged_segments": q("SELECT count(*) FROM segments"),
        "human_only": q("SELECT count(*) FROM docs WHERE has_human=1 AND asr_cues=0"),
        "asr_only": q("SELECT count(*) FROM docs WHERE has_human=0 AND asr_cues>0"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", default="", help="comma separated dates to rebuild incrementally")
    ap.add_argument("--full", action="store_true", help="full rebuild (default when no --dates)")
    ap.add_argument("--no-combined", action="store_true", help="skip the combined jsonl.gz on --full")
    args = ap.parse_args(argv)
    selected = [d.strip() for d in args.dates.split(",") if d.strip()]
    full = args.full or not selected
    all_rows = load_rows()
    if full:
        dates = list(all_rows)
    else:
        dates = [d for d in selected if d in all_rows]
        unknown = [d for d in selected if d not in all_rows]
        if unknown:
            print("no asr/archive for:", ", ".join(unknown), file=sys.stderr)
    conn = open_db(full)
    t0 = time.time()
    docs = []
    for n, d in enumerate(dates, 1):
        r = all_rows[d]
        asr = parse_asr(ASR_DIR / f"{d}.lrc")
        doc, docrow, hrecs, asr_rows, merged, _ = build_doc(r, asr)
        if not full:
            conn.execute("DELETE FROM docs WHERE date=?", (d,))
            conn.execute("DELETE FROM human WHERE date=?", (d,))
            conn.execute("DELETE FROM segments WHERE date=?", (d,))
            conn.execute("DELETE FROM asr WHERE date=?", (d,))
        conn.execute("INSERT OR REPLACE INTO docs VALUES(?,?,?,?,?,?,?,?,?,?)", docrow)
        conn.executemany("INSERT INTO human(date,idx,start_orig,start_refined,end_refined,text,is_content,score)"
                         " VALUES(?,?,?,?,?,?,?,?)",
                         [(d, c["idx"], c["start_orig"], c["start_refined"], c["end_refined"],
                           c["text"], c["is_content"], c["score"]) for c in hrecs])
        conn.executemany("INSERT INTO segments VALUES(?,?,?,?,?,?)",
                         [(d, seq, s, e, k, t) for seq, (s, e, k, t) in enumerate(merged)])
        conn.executemany("INSERT INTO asr VALUES(?,?,?,?)", asr_rows)
        write_export(doc)
        docs.append(doc)
        if n % 100 == 0:
            print("done", n, "/", len(dates), flush=True)
    conn.commit()
    stats = recompute_stats(conn)
    if full:
        conn.execute("VACUUM")
    conn.close()
    # manifest (merge with existing entries on incremental runs)
    manifest = {}
    if MANIFEST.exists():
        try:
            manifest = json.load(open(MANIFEST, encoding="utf-8")).get("dates", {})
        except Exception:
            manifest = {}
    for doc in docs:
        manifest[doc["date"]] = {"title": doc["title"], "source": doc["source"],
                                 "has_human": doc["has_human"], "style": doc["style"],
                                 "segments": len(doc["segments"])}
    # drop manifest entries whose files disappeared
    manifest = {k: v for k, v in manifest.items() if (EXPORT_DIR / f"{k}.jsonl.gz").exists()}
    manifest = dict(sorted(manifest.items()))
    old_manifest = {}
    try:
        old_manifest = json.load(open(MANIFEST, encoding="utf-8"))
    except Exception:
        pass
    if old_manifest.get("dates") != manifest or not MANIFEST.exists():
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        json.dump({"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "dates": manifest},
                  open(MANIFEST, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump(stats, open(STATS, "w"), ensure_ascii=False, indent=1)
    if full and not args.no_combined:
        with gzip.open(EXPORT, "wt", encoding="utf-8") as fh:
            for d in sorted(docs, key=lambda x: x["date"]):
                fh.write(json.dumps(d, ensure_ascii=False) + "\n")
    print(json.dumps(stats, ensure_ascii=False))
    print("dates", len(dates), "in %.1fs" % (time.time() - t0),
          "db MB", round(DB.stat().st_size / 1e6, 1))


if __name__ == "__main__":
    main()
