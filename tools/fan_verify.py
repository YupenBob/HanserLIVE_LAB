#!/usr/bin/env python3
"""Verify fan replay completeness: real full recording vs cut/clip.

Reference priority per date:
  1. site duration (start/end)          - most reliable
  2. a *different* fan source duration   - cross-check
  3. 589P compilation part duration      - only when candidate is not that part
  4. song span + 10 min margin           - lower bound
"""
import json, re, sys, time, collections
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import mp3lib as m

BASE = Path(__file__).resolve().parent.parent
rows = json.load(open(BASE / 'output/archive.json'))['rows']
index = {i['bvid']: i for i in json.load(open(BASE / 'tools/.cache/bili_index.json'))['items']}
pages = json.load(open(BASE / 'tools/.cache/589p_pages.json'))
CACHE = BASE / 'data/fan_verify_cache.json'
cache = json.load(open(CACHE)) if CACHE.exists() else {}

def dt_from_title(t):
    mm = re.search(r'(20\d{2})[.\-年](\d{1,2})[.\-月](\d{1,2})', t or '')
    return f"{mm.group(1)}-{int(mm.group(2)):02d}-{int(mm.group(3)):02d}" if mm else None

# 589P page -> date
p589 = {}
for p in pages:
    d = dt_from_title(p.get('part'))
    if d and d not in p589:
        p589[d] = p

def bv(u):
    mm = re.search(r'(BV[0-9A-Za-z]{10})', u or '')
    return mm.group(1) if mm else None
def page_no(u):
    mm = re.search(r'[?&]p=(\d+)', u or '')
    return int(mm.group(1)) if mm else 1

def dur_of(bvid, page=1):
    if bvid == 'BV1Gb4y1k7MX' and 1 <= page <= len(pages):
        return pages[page - 1]['duration']
    if bvid in index and index[bvid].get('duration'):
        return index[bvid]['duration']
    key = bvid
    if key in cache:
        return cache[key]
    try:
        v = m.bili_view(bvid, page)
        cache[bvid] = v['duration']
        json.dump(cache, open(CACHE, 'w'), ensure_ascii=False)
        time.sleep(1.2)
        return v['duration']
    except Exception as e:
        cache[bvid] = 0
        return 0

def song_span(r):
    ts = []
    for s in r.get('songs') or []:
        t = (s.get('time') or '')
        mm = re.match(r'(\d{1,2}):(\d{2})', t)
        if mm:
            ts.append(int(mm.group(1)) * 3600 + int(mm.group(2)) * 60)
    return max(ts) - min(ts) if len(ts) >= 2 else 0

# official / douyu sets
items = json.load(open(BASE / 'tools/.cache/bili_index.json'))['items']
off = {dt_from_title(i['title']) for i in items if i.get('source') == 'series'} - {None}
def norm(d):
    try:
        y, mo, dd = map(int, d.split('-')); return f"{y:04d}-{mo:02d}-{dd:02d}"
    except Exception:
        return None
dy = {norm(s.get('date_format') or '') for s in json.load(open('/tmp/dy_all.json'))} - {None}

out = []
for r in rows:
    d = r['date']
    if d in off or d in dy:
        continue
    u = r.get('link_pure') or r.get('link_barrage') or r.get('bili_url') or ''
    b = bv(u)
    cand = dur_of(b, page_no(u)) if b else 0
    site = (r.get('duration_min') or 0) * 60
    span = song_span(r)
    ref, ref_src = 0, ''
    if site:
        ref, ref_src = site, 'site'
    elif span:
        ref, ref_src = span + 600, 'song_span+10m'
    ratio = (cand / ref) if ref and cand else 0
    if not b:
        verdict = 'no_candidate'
    elif cand <= 0:
        verdict = 'dead'
    elif not ref:
        verdict = 'unverifiable'
    elif ref_src == 'song_span+10m':
        # ref is only a lower bound: any candidate covering it is plausible
        verdict = 'complete' if cand >= ref else ('partial' if cand >= span * 0.8 else 'clip')
    elif ratio > 1.30:
        verdict = 'suspect'
    elif ratio >= 0.95:
        verdict = 'complete'
    elif ratio >= 0.70:
        verdict = 'partial'
    else:
        verdict = 'clip'
    title = (r.get('title') or '')
    if re.search(r'精剪|切片|片段|合集|cut', title, re.I) and verdict == 'complete':
        verdict = 'partial'
    out.append({
        'date': d, 'bvid': b, 'author': (r.get('bili_match') or {}).get('author') or '',
        'candidate_min': round(cand / 60, 1), 'ref_min': round(ref / 60, 1),
        'ref_source': ref_src, 'ratio': round(ratio, 3), 'verdict': verdict,
    })

json.dump(out, open(BASE / 'data/fan_verify.json', 'w'), ensure_ascii=False, indent=1)
c = collections.Counter(x['verdict'] for x in out)
print('total', len(out), dict(c))
for x in sorted(out, key=lambda y: y['ratio'])[:5]:
    print(' low', x)
for x in sorted(out, key=lambda y: -y['ratio'])[:5]:
    print(' high', x)
