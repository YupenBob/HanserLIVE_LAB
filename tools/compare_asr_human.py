#!/usr/bin/env python3
"""Compare Youdao ASR (output/asr/*.lrc) with human transcripts (archive.json content)."""
import json, re, glob, os, statistics, csv
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
rows = {r["date"]: r for r in json.load(open(BASE / "output/archive.json"))["rows"]}
asr_dates = {os.path.basename(f)[:10] for f in glob.glob(str(BASE / "output/asr/*.lrc"))}

HPAT = re.compile(r"^\s*(\d{1,2})\s*[:：.]\s*(\d{2})\s*(?:[:：]\s*(\d{2}))?\s*")
LPAT = re.compile(r"^\[(\d+):(\d+)\](.*)$")


def parse_h(content):
    cues, cur = [], None
    for line in content.splitlines():
        m = HPAT.match(line)
        if m:
            if cur:
                cues.append(cur)
            h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
            cur = [h * 3600 + mi * 60 + s, line[m.end():].strip()]
        elif cur and line.strip():
            cur[1] += " " + line.strip()
    if cur:
        cues.append(cur)
    return cues


def parse_lrc(path):
    out = []
    for line in open(path, encoding="utf-8", errors="ignore"):
        m = LPAT.match(line.strip())
        if m:
            out.append((int(m.group(1)) * 60 + int(m.group(2)), m.group(3).strip()))
    return out


def norm(s):
    return re.sub(r"[^\w\u4e00-\u9fff]", "", s.lower())


def grams(s, n=3):
    return {s[i:i + n] for i in range(max(0, len(s) - n + 1))}


def main():
    both = sorted(set(rows) & asr_dates)
    out = []
    for d in both:
        r = rows[d]
        if (r.get("transcript_chars") or 0) <= 0:
            continue
        h = parse_h(r["content"])
        if not h:
            continue
        a = parse_lrc(BASE / f"output/asr/{d}.lrc")
        a_norm = "".join(norm(t) for _, t in a)
        ag = grams(a_norm)
        cvals = []
        for i, (t, txt) in enumerate(h):
            end = h[i + 1][0] if i + 1 < len(h) else t + 600
            win = "".join(txt2 for st, txt2 in a if t - 120 <= st <= end + 120)
            g = grams(norm(txt))
            if not g:
                continue
            cvals.append((len(g & grams(win)) / len(g), len(g & ag) / len(g), len(g)))
        tot = sum(x[2] for x in cvals) or 1
        win_cov = sum(x[0] * x[2] for x in cvals) / tot
        all_cov = sum(x[1] * x[2] for x in cvals) / tot
        # timing shift (5-min bins)
        hb, ab = {}, {}
        for t, txt in h:
            hb.setdefault(t // 300, []).append(txt)
        for t, txt in a:
            ab.setdefault(t // 300, []).append(txt)
        hb = {k: grams(norm("".join(v))) for k, v in hb.items()}
        ab = {k: grams(norm("".join(v))) for k, v in ab.items()}
        best, bscore = 0, 0
        for sh in range(-12, 13):
            num = den = 0
            for k, g in hb.items():
                ag2 = ab.get(k + sh, set())
                num += len(g & ag2)
                den += len(g)
            sc = num / den if den else 0
            if sc > bscore:
                best, bscore = sh, sc
        out.append({
            "date": d, "source": None,
            "human_cues": len(h), "asr_cues": len(a),
            "human_chars": sum(len(norm(t)) for _, t in h),
            "asr_chars": len(a_norm),
            "human_last_min": round(h[-1][0] / 60, 1),
            "asr_last_min": round(a[-1][0] / 60, 1) if a else 0,
            "win_cov": round(win_cov, 3), "all_cov": round(all_cov, 3),
            "best_shift_5min": best, "best_shift_score": round(bscore, 3),
        })
    Path(BASE / "data/asr_human_compare.json").write_text(
        json.dumps(out, ensure_ascii=False), encoding="utf-8")
    with open(BASE / "data/asr_human_compare.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(out[0]))
        w.writeheader(); w.writerows(out)
    print("compared", len(out))
    for key in ("win_cov", "all_cov", "best_shift_score"):
        vals = sorted(x[key] for x in out)
        print(key, "median", vals[len(vals)//2], "p10", vals[len(vals)//10], "p90", vals[9*len(vals)//10])
    print("chars ratio (asr/human) median",
          statistics.median(x["asr_chars"] / x["human_chars"] for x in out))


if __name__ == "__main__":
    main()
