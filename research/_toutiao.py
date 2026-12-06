#!/usr/bin/env python3
"""toutiao (so.toutiao.com) search scraper -> (title, bilibili bv / douyu id)."""
import subprocess, re, json, html, sys, time, urllib.parse

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36'

def fetch(q):
    url = 'https://so.toutiao.com/search?keyword=' + urllib.parse.quote(q)
    p = subprocess.run(['curl','-s','-m','30','-A',UA,'-L',url], capture_output=True)
    return p.stdout.decode('utf-8','ignore')

def parse(h):
    items = []
    for raw in re.findall(r'cr-params="(.*?)"', h, re.S):
        s = html.unescape(raw)
        try:
            d = json.loads(s)
        except Exception:
            continue
        t = d.get('title') or ''
        u = urllib.parse.unquote(d.get('url') or '')
        bv = re.search(r'(BV[0-9A-Za-z]{10})', u)
        dy = re.search(r'v\.douyu\.com/show/([0-9A-Za-z]+)', u)
        yk = re.search(r'v\.youku\.com/v_show/id_([0-9A-Za-z=]+)', u)
        if not (bv or dy or yk):
            continue
        items.append({'title': t, 'bv': bv.group(1) if bv else '',
                      'douyu': dy.group(1) if dy else '',
                      'youku': yk.group(1) if yk else '',
                      'url': u[:400]})
    # dedup
    seen=set(); out=[]
    for x in items:
        k = x['bv'] or x['douyu'] or x['youku'] or x['title']
        if k in seen: continue
        seen.add(k); out.append(x)
    return out

if __name__ == '__main__':
    qs = json.load(open(sys.argv[1]))
    out = {}
    for q in qs:
        h = fetch(q)
        it = parse(h)
        out[q] = it
        print(f"[{len(it):3d}] {q}", flush=True)
        for x in it[:6]:
            print("     ", x['title'][:80], "|", x['bv'] or x['douyu'] or x['youku'], flush=True)
        time.sleep(1.2)
    json.dump(out, open(sys.argv[2],'w'), ensure_ascii=False, indent=1)
