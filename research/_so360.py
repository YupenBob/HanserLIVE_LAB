#!/usr/bin/env python3
import subprocess, re, html, json, sys, time, urllib.parse

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36'

def fetch(url, timeout=20):
    p = subprocess.run(['curl','-s','-m',str(timeout),'-A',UA,'-L','-e','https://www.so.com/',
                        '-c','/tmp/_so_cj.txt','-b','/tmp/_so_cj.txt', url],
                       capture_output=True)
    return p.stdout.decode('utf-8','ignore')

def parse(h):
    out=[]
    for b in re.findall(r'<li class="res-list".*?</li>', h, re.S):
        t = html.unescape(re.sub(r'\s+',' ', re.sub(r'<[^>]+>',' ', b))).strip()
        links = re.findall(r'href="([^"]+)"', b)
        real = [u for u in links if 'so.com/link' not in u and u.startswith('http')]
        fake = [u for u in links if 'so.com/link' in u]
        out.append({'text': t[:400], 'real': real, 'redirect': fake[:1]})
    return out

def search(q, pages=(1,2)):
    res=[]
    for pn in pages:
        url = 'https://www.so.com/s?' + urllib.parse.urlencode({'q': q, 'pn': pn})
        h = fetch(url)
        rs = parse(h)
        if not rs: break
        for r in rs:
            r['q']=q; r['pn']=pn
        res += rs
        time.sleep(1.2)
    return res

if __name__ == '__main__':
    queries = json.load(open(sys.argv[1]))
    all_r=[]
    for q in queries:
        rs = search(q)
        all_r += rs
        print(f"[{len(rs):2d}] {q}", flush=True)
    json.dump(all_r, open(sys.argv[2],'w'), ensure_ascii=False, indent=1)
    print("total", len(all_r))
