#!/usr/bin/env python3
"""Search the merged transcript database by keyword (date/time/source/text).

Usage: python3 tools/transcript_search.py "户松遥" [--date 2020-09-02] [--limit 20]
       python3 tools/transcript_search.py "游戏" --kind human
"""
import argparse, sqlite3, sys
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "data/transcript_db.sqlite"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--date", default="")
    ap.add_argument("--kind", default="", choices=["", "human", "asr"])
    ap.add_argument("--limit", type=int, default=20)
    a = ap.parse_args()
    c = sqlite3.connect(DB)
    q = "SELECT date,start,end,kind,text FROM segments WHERE text LIKE ?"
    p = [f"%{a.query}%"]
    if a.date:
        q += " AND date=?"; p.append(a.date)
    if a.kind:
        q += " AND kind=?"; p.append(a.kind)
    q += " ORDER BY date,start LIMIT ?"; p.append(a.limit)
    rows = c.execute(q, p).fetchall()
    for d, s, e, k, t in rows:
        print(f"{d} {int(s)//60:03d}:{int(s)%60:02d} [{k}] {t[:120]}")
    print(f"-- {len(rows)} hits", file=sys.stderr)


if __name__ == "__main__":
    main()
